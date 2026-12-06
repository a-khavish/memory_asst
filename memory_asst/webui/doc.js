// memory_asst documentation window (memory_asst --doc). Pure static
// reference content -- no pywebview.api calls anywhere in this file,
// since there's nothing here that needs the running app at all. See
// webui_app.py's own launch_doc_window docstring for why this is a
// completely separate window/page rather than a section bolted onto
// the main app.
//
// DOC_SECTIONS (defined in doc-content.js, loaded before this file)
// is a flat array of {id, group, title, html} objects -- this file
// only handles building the nav from that list and switching which
// section is visible. Adding a new section later means adding one
// entry to that array; nothing here needs to change.

function renderDocNav() {
  const nav = document.getElementById("doc-nav");
  let currentGroup = null;
  DOC_SECTIONS.forEach((section) => {
    if (section.group !== currentGroup) {
      currentGroup = section.group;
      const label = document.createElement("div");
      label.className = "doc-nav-group-label";
      label.textContent = currentGroup;
      nav.appendChild(label);
    }
    const item = document.createElement("a");
    item.className = "doc-nav-item";
    item.textContent = section.title;
    item.href = "#" + section.id;
    item.dataset.sectionId = section.id;
    item.addEventListener("click", (e) => {
      e.preventDefault();
      showDocSection(section.id);
    });
    nav.appendChild(item);
  });
}

function renderDocContent() {
  const content = document.getElementById("doc-content");
  DOC_SECTIONS.forEach((section) => {
    const div = document.createElement("div");
    div.className = "doc-section";
    div.id = "doc-section-" + section.id;
    div.innerHTML = section.html;
    content.appendChild(div);
  });
}

function showDocSection(id) {
  const target = document.getElementById("doc-section-" + id);
  if (!target) return;
  document.querySelectorAll(".doc-section.active").forEach((el) => el.classList.remove("active"));
  document.querySelectorAll(".doc-nav-item.active").forEach((el) => el.classList.remove("active"));
  target.classList.add("active");
  const navItem = document.querySelector(`.doc-nav-item[data-section-id="${id}"]`);
  if (navItem) navItem.classList.add("active");
  document.getElementById("doc-content-wrap").scrollTop = 0;
  history.replaceState(null, "", "#" + id);
}

document.addEventListener("DOMContentLoaded", () => {
  renderDocNav();
  renderDocContent();

  // In-content cross-links (e.g. "see Variables" inside a section's
  // own HTML body) use plain <a href="#section-id">, the same as any
  // ordinary anchor link -- but there's no real element with that
  // bare id anywhere in the page (sections are id="doc-section-X",
  // not id="X"), so the browser's own default anchor-jump behavior
  // does nothing visible at all. Event delegation on the content
  // container catches every one of these (present now or added by a
  // later doc-content.js edit, without needing its own listener) and
  // routes it through the SAME showDocSection() the nav itself uses.
  document.getElementById("doc-content").addEventListener("click", (e) => {
    const link = e.target.closest("a[href^='#']");
    if (!link) return;
    const id = link.getAttribute("href").slice(1);
    if (!DOC_SECTIONS.some((s) => s.id === id)) return;
    e.preventDefault();
    showDocSection(id);
  });

  const requested = (location.hash || "").slice(1);
  const validIds = DOC_SECTIONS.map((s) => s.id);
  showDocSection(validIds.includes(requested) ? requested : DOC_SECTIONS[0].id);
});
