// memory_asst native capture -- Windows only.
//
// Two capture mechanisms, both lower-level than what pynput uses on
// Windows (which is itself a WH_KEYBOARD_LL hook, so this doesn't beat
// pynput on keyboard fidelity, but does on mouse: pynput uses
// WH_MOUSE_LL, which only reports button/wheel events at the OS's
// synthesized-cursor level, whereas Raw Input (RIDEV_INPUTSINK) gives
// every intermediate movement sample between a button down and up --
// which is what actually lets a drag be reconstructed as a full path
// instead of just inferred from two click points.
//
//   1. WH_KEYBOARD_LL -- low-level keyboard hook. Reports raw virtual-key
//      code + hardware scan code + extended-key flag for every key,
//      including ones Windows has no name for.
//   2. RegisterRawInputDevices (usage page 0x01 / usage 0x02, generic
//      mouse) with RIDEV_INPUTSINK -- delivers every raw mouse sample
//      (movement deltas, button transitions, wheel) to a message-only
//      window regardless of which window has focus.
//
// Each captured event is written to stdout as one JSON line and
// immediately flushed, so a parent process (memory_asst's Python side,
// see native_bridge.py) can read it as a live stream via a pipe.
//
// NOT implemented here (documented, not solved): true multi-finger
// precision-touchpad gesture decoding. That requires subscribing to
// the HID Digitizer usage page (0x0D, usage 0x05) via RegisterRawInputDevices
// and parsing multi-contact HID reports yourself -- Windows' PTP driver
// normally converts that into synthesized mouse/WM_POINTER messages
// before it reaches most apps, which is what this program (and pynput)
// both rely on. A single-finger physical click-drag on a touchpad is
// captured correctly by the raw mouse path above; multi-finger gestures
// (3-finger drag, pinch, etc.) are not decoded into anything beyond
// whatever mouse-shaped messages Windows itself chooses to synthesize
// for them, which -- per the earlier bug report -- is sometimes a
// synthetic keyboard code burst rather than real mouse messages.

#define WIN32_LEAN_AND_MEAN
// UNICODE/_UNICODE must be defined explicitly here, before <windows.h>
// is included -- without them, the Win32 API macros (WNDCLASSEX,
// RegisterClassEx, CreateWindowEx, ...) resolve to their ANSI (`A`)
// variants, which don't accept the L"..." wide-string literals this
// file uses below. Visual Studio IDE *projects* define these two
// macros automatically via their own default project settings, which
// is almost certainly why this went unnoticed -- but build.bat
// deliberately invokes cl.exe directly, matching a bare command-line
// build with no project file behind it, which does NOT get that
// default. Confirmed as a real, reproducible build failure (not just
// a theoretical one) via a clean cross-compile against real Win32
// headers with no other flags -- Unicode/CreateWindowExA argument-
// type mismatch, exactly what's fixed by defining these before this
// header is pulled in.
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <cstdio>
#include <cstdint>
#include <string>

static LARGE_INTEGER g_freq;
static LARGE_INTEGER g_startTime;
static HHOOK g_keyboardHook = nullptr;

static double now_seconds() {
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return double(t.QuadPart - g_startTime.QuadPart) / double(g_freq.QuadPart);
}

// Unbuffered, immediately-flushed line write -- the Python side is
// reading this as a live stream, not a batch file.
static void emit(const std::string& json_line) {
    fwrite(json_line.data(), 1, json_line.size(), stdout);
    fputc('\n', stdout);
    fflush(stdout);
}

// ---- Keyboard: WH_KEYBOARD_LL --------------------------------------------

static LRESULT CALLBACK LowLevelKeyboardProc(int nCode, WPARAM wParam, LPARAM lParam) {
    if (nCode == HC_ACTION) {
        auto* kb = reinterpret_cast<KBDLLHOOKSTRUCT*>(lParam);
        bool pressed = (wParam == WM_KEYDOWN || wParam == WM_SYSKEYDOWN);
        bool released = (wParam == WM_KEYUP || wParam == WM_SYSKEYUP);
        if (pressed || released) {
            bool extended = (kb->flags & LLKHF_EXTENDED) != 0;
            char buf[160];
            snprintf(buf, sizeof(buf),
                     "{\"type\":\"key\",\"t\":%.6f,\"vk\":%lu,\"scan\":%lu,"
                     "\"extended\":%s,\"pressed\":%s}",
                     now_seconds(), kb->vkCode, kb->scanCode,
                     extended ? "true" : "false",
                     pressed ? "true" : "false");
            emit(buf);
        }
    }
    // Never swallow the keystroke -- this tool observes, it doesn't intercept.
    return CallNextHookEx(g_keyboardHook, nCode, wParam, lParam);
}

// ---- Mouse: Raw Input ------------------------------------------------------

static void handle_raw_mouse(const RAWMOUSE& mouse) {
    POINT pt;
    GetCursorPos(&pt);  // always-correct absolute position; deltas can drift
    double t = now_seconds();

    // Movement sample (throttled by the caller via move-distance check
    // done in Python; here we just report every sample we get -- Win32
    // raw input is already coalesced by the OS at roughly display refresh
    // rate, so this isn't as noisy as it sounds).
    if (mouse.lLastX != 0 || mouse.lLastY != 0) {
        char buf[128];
        snprintf(buf, sizeof(buf), "{\"type\":\"mouse_move\",\"t\":%.6f,\"x\":%ld,\"y\":%ld}",
                 t, (long)pt.x, (long)pt.y);
        emit(buf);
    }

    struct ButtonFlag { USHORT down; USHORT up; const char* name; };
    static const ButtonFlag flags[] = {
        {RI_MOUSE_LEFT_BUTTON_DOWN,   RI_MOUSE_LEFT_BUTTON_UP,   "left"},
        {RI_MOUSE_RIGHT_BUTTON_DOWN,  RI_MOUSE_RIGHT_BUTTON_UP,  "right"},
        {RI_MOUSE_MIDDLE_BUTTON_DOWN, RI_MOUSE_MIDDLE_BUTTON_UP, "middle"},
    };
    for (const auto& f : flags) {
        if (mouse.usButtonFlags & f.down) {
            char buf[128];
            snprintf(buf, sizeof(buf),
                     "{\"type\":\"mouse_button\",\"t\":%.6f,\"button\":\"%s\",\"pressed\":true,\"x\":%ld,\"y\":%ld}",
                     t, f.name, (long)pt.x, (long)pt.y);
            emit(buf);
        }
        if (mouse.usButtonFlags & f.up) {
            char buf[128];
            snprintf(buf, sizeof(buf),
                     "{\"type\":\"mouse_button\",\"t\":%.6f,\"button\":\"%s\",\"pressed\":false,\"x\":%ld,\"y\":%ld}",
                     t, f.name, (long)pt.x, (long)pt.y);
            emit(buf);
        }
    }

    if (mouse.usButtonFlags & (RI_MOUSE_WHEEL | RI_MOUSE_HWHEEL)) {
        // True division, not integer division: Precision Touchpads
        // (and mice in smooth-scroll mode) report gentle scrolling as
        // a stream of these same wheel messages with |delta| well
        // under WHEEL_DELTA per message -- that's how the driver
        // represents "scrolled a little", the same way a real notch
        // is "scrolled by exactly WHEEL_DELTA". Integer-dividing that
        // by 120 truncates it to 0 for the vast majority of touchpad
        // messages, which is why touchpad scrolling was going
        // undetected. A conventional wheel mouse always reports whole
        // multiples of WHEEL_DELTA, so this doesn't change its
        // behavior at all: 120/120.0 is still exactly 1.0.
        //
        // RI_MOUSE_HWHEEL (horizontal -- Shift+wheel, a tilt-wheel
        // click, or a trackpad's two-finger horizontal swipe) used to
        // be silently dropped entirely here: only RI_MOUSE_WHEEL was
        // ever checked, so a horizontal scroll produced no event at
        // all. usButtonData carries a positive value for a right-tilt
        // in Microsoft's own convention; negated below so the sign
        // matches this app's existing dx convention (positive dx =
        // scroll right, matching pynput's own Button.scroll_right ->
        // dx=+1 -- see recorder.py's _on_scroll and pynput's own
        // _xorg.py _SCROLL_BUTTONS table).
        double dx = 0.0, dy = 0.0;
        if (mouse.usButtonFlags & RI_MOUSE_WHEEL) {
            SHORT delta = (SHORT)mouse.usButtonData;
            dy = (double)delta / (double)WHEEL_DELTA;
        }
        if (mouse.usButtonFlags & RI_MOUSE_HWHEEL) {
            SHORT delta = (SHORT)mouse.usButtonData;
            dx = -(double)delta / (double)WHEEL_DELTA;
        }
        char buf[160];
        snprintf(buf, sizeof(buf),
                 "{\"type\":\"scroll\",\"t\":%.6f,\"dx\":%.4f,\"dy\":%.4f,\"x\":%ld,\"y\":%ld}",
                 t, dx, dy, (long)pt.x, (long)pt.y);
        emit(buf);
    }
}

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    if (msg == WM_INPUT) {
        UINT size = 0;
        GetRawInputData((HRAWINPUT)lParam, RID_INPUT, nullptr, &size, sizeof(RAWINPUTHEADER));
        if (size > 0) {
            std::string buf(size, '\0');
            if (GetRawInputData((HRAWINPUT)lParam, RID_INPUT, buf.data(), &size,
                                 sizeof(RAWINPUTHEADER)) == size) {
                auto* raw = reinterpret_cast<RAWINPUT*>(buf.data());
                if (raw->header.dwType == RIM_TYPEMOUSE) {
                    handle_raw_mouse(raw->data.mouse);
                }
            }
        }
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProc(hwnd, msg, wParam, lParam);
}

// Ctrl+C / console close -> clean shutdown instead of an abrupt kill,
// so the Python parent sees a clean EOF on the pipe rather than a
// broken-pipe error.
static BOOL WINAPI ConsoleCtrlHandler(DWORD ctrlType) {
    PostQuitMessage(0);
    return TRUE;
}

int main() {
    QueryPerformanceFrequency(&g_freq);
    QueryPerformanceCounter(&g_startTime);

    // Unbuffered stdout: we want each JSON line to reach the pipe the
    // instant it's written, not whenever the C runtime's buffer fills.
    setvbuf(stdout, nullptr, _IONBF, 0);

    SetConsoleCtrlHandler(ConsoleCtrlHandler, TRUE);

    HINSTANCE hInstance = GetModuleHandle(nullptr);

    WNDCLASSEX wc = {};
    wc.cbSize = sizeof(WNDCLASSEX);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = hInstance;
    wc.lpszClassName = L"MemoryAsstCaptureWnd";
    RegisterClassEx(&wc);

    // HWND_MESSAGE: a message-only window. No visible window, no taskbar
    // entry, but still a valid target for RIDEV_INPUTSINK raw input.
    HWND hwnd = CreateWindowEx(0, wc.lpszClassName, L"", 0, 0, 0, 0, 0,
                                HWND_MESSAGE, nullptr, hInstance, nullptr);
    if (!hwnd) {
        fprintf(stderr, "Failed to create message-only window\n");
        return 1;
    }

    RAWINPUTDEVICE rid = {};
    rid.usUsagePage = 0x01;  // Generic Desktop Controls
    rid.usUsage = 0x02;      // Mouse
    rid.dwFlags = RIDEV_INPUTSINK;  // receive input even without focus
    rid.hwndTarget = hwnd;
    if (!RegisterRawInputDevices(&rid, 1, sizeof(rid))) {
        fprintf(stderr, "RegisterRawInputDevices failed: %lu\n", GetLastError());
        return 1;
    }

    g_keyboardHook = SetWindowsHookEx(WH_KEYBOARD_LL, LowLevelKeyboardProc, hInstance, 0);
    if (!g_keyboardHook) {
        fprintf(stderr, "SetWindowsHookEx failed: %lu\n", GetLastError());
        return 1;
    }

    emit("{\"type\":\"ready\"}");

    MSG msg;
    while (GetMessage(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessage(&msg);
    }

    UnhookWindowsHookEx(g_keyboardHook);
    return 0;
}
