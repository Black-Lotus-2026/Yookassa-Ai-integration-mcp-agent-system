/* Busy button state for server forms */
for (const form of document.querySelectorAll("form[data-busy]")) {
  const button = form.querySelector('button[type="submit"]');
  if (!button) continue;
  const label = button.textContent;
  form.addEventListener("submit", (event) => {
    if (button.disabled) {
      event.preventDefault();
      return;
    }
    button.disabled = true;
    button.textContent = form.dataset.busy;
  });
  window.addEventListener("pageshow", () => {
    button.disabled = false;
    button.textContent = label;
  });
}

/* Clipboard copy for demo invoice link */
const copy = document.querySelector("[data-copy]");
const link = document.querySelector("[data-demo-link]");
if (copy && link && navigator.clipboard) {
  copy.hidden = false;
  copy.addEventListener("click", async () => {
    const status = document.querySelector("[data-copy-status]");
    try {
      await navigator.clipboard.writeText(link.href);
      if (status) status.textContent = "Ссылка скопирована";
    } catch {
      if (status) status.textContent = "Откройте демоссылку и скопируйте адрес";
    }
  });
}

/* Desktop sidebar collapse */
const RAIL_KEY = "yookassa_rail_collapsed";
const railToggle = document.querySelector("[data-rail-toggle]");
if (railToggle) {
  try {
    if (localStorage.getItem(RAIL_KEY) === "1") {
      document.body.classList.add("rail-collapsed");
      railToggle.setAttribute("aria-label", "Развернуть боковую панель");
    }
  } catch {
    /* ignore storage restrictions */
  }
  railToggle.addEventListener("click", () => {
    const collapsed = document.body.classList.toggle("rail-collapsed");
    railToggle.setAttribute("aria-label", collapsed ? "Развернуть боковую панель" : "Свернуть боковую панель");
    try {
      localStorage.setItem(RAIL_KEY, collapsed ? "1" : "0");
    } catch {
      /* ignore */
    }
  });
}

/* Mobile drawer navigation */
const sidebar = document.getElementById("sidebar");
const drawerOpenBtn = document.querySelector("[data-drawer-open]");
const drawerCloseBtn = document.querySelector("[data-drawer-close]");
const drawerBackdrop = document.querySelector("[data-drawer-backdrop]");

function setDrawerOpen(open) {
  if (!sidebar) return;
  sidebar.classList.toggle("is-open", open);
  if (drawerBackdrop) drawerBackdrop.hidden = !open;
  if (drawerOpenBtn) drawerOpenBtn.setAttribute("aria-expanded", open ? "true" : "false");
  if (open && drawerCloseBtn) drawerCloseBtn.focus();
}

if (drawerOpenBtn) drawerOpenBtn.addEventListener("click", () => setDrawerOpen(true));
if (drawerCloseBtn) drawerCloseBtn.addEventListener("click", () => setDrawerOpen(false));
if (drawerBackdrop) drawerBackdrop.addEventListener("click", () => setDrawerOpen(false));

/* Collapsible navigation tree sections */
for (const toggle of document.querySelectorAll("[data-group-toggle]")) {
  const group = toggle.closest("[data-nav-group]");
  const items = group?.querySelector(".nav-group-items");
  if (!items) continue;
  toggle.addEventListener("click", () => {
    const expanded = toggle.getAttribute("aria-expanded") !== "false";
    toggle.setAttribute("aria-expanded", expanded ? "false" : "true");
    items.hidden = expanded;
  });
}

/* Org / Shop switcher popovers */
const popoverToggles = [...document.querySelectorAll("[data-popover-toggle]")];
function closePopovers(exceptId = null) {
  for (const btn of popoverToggles) {
    const targetId = btn.dataset.popoverToggle;
    const panel = document.getElementById(targetId);
    if (!panel) continue;
    if (targetId === exceptId) continue;
    panel.hidden = true;
    btn.setAttribute("aria-expanded", "false");
  }
}

for (const btn of popoverToggles) {
  btn.addEventListener("click", (event) => {
    event.stopPropagation();
    const targetId = btn.dataset.popoverToggle;
    const panel = document.getElementById(targetId);
    if (!panel) return;
    const willOpen = panel.hidden;
    closePopovers(willOpen ? targetId : null);
    panel.hidden = !willOpen;
    btn.setAttribute("aria-expanded", willOpen ? "true" : "false");
  });
}

/* Inline guide toggle ("Как работает поиск") */
for (const btn of document.querySelectorAll("[data-toggle-target]")) {
  const target = document.getElementById(btn.dataset.toggleTarget);
  if (!target) continue;
  btn.addEventListener("click", () => {
    const willOpen = target.hidden;
    target.hidden = !willOpen;
    btn.setAttribute("aria-expanded", willOpen ? "true" : "false");
  });
}

/* Floating support widget */
const supportToggle = document.querySelector("[data-support-toggle]");
const supportClose = document.querySelector("[data-support-close]");
const supportPopover = document.getElementById("support-popover");

function setSupportOpen(open) {
  if (!supportPopover || !supportToggle) return;
  supportPopover.hidden = !open;
  supportToggle.setAttribute("aria-expanded", open ? "true" : "false");
}

if (supportToggle && supportPopover) {
  supportToggle.addEventListener("click", (event) => {
    event.stopPropagation();
    setSupportOpen(supportPopover.hidden);
  });
  if (supportClose) {
    supportClose.addEventListener("click", () => setSupportOpen(false));
  }
}

document.addEventListener("click", (event) => {
  if (!event.target.closest(".switcher-wrap")) closePopovers();
  if (supportPopover && !supportPopover.hidden && !event.target.closest(".support-widget")) {
    setSupportOpen(false);
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    setDrawerOpen(false);
    closePopovers();
    setSupportOpen(false);
  }
});

/* Client-side table filtering & CSV export */
for (const form of document.querySelectorAll("[data-filter-form]")) {
  const key = form.dataset.filterForm;
  const container = document.querySelector(`[data-filter-container="${key}"]`);
  const table = container?.querySelector(`[data-filter-table="${key}"]`);
  if (!container || !table) continue;

  const tableWrap = table.closest(".table-wrap");
  const emptyState = container.querySelector("[data-filter-empty]");
  const rows = [...table.querySelectorAll("tbody tr")];

  function applyFilters() {
    const q = (form.elements.q?.value || "").trim().toLowerCase();
    const status = form.elements.status?.value || "";
    const checkState = form.elements.check_state?.value || "";
    const dateOn = form.elements.date_on?.value || "";
    const minRaw = form.elements.min_amount?.value;
    const maxRaw = form.elements.max_amount?.value;
    const minAmount = minRaw !== undefined && minRaw !== "" ? Number(minRaw) : null;
    const maxAmount = maxRaw !== undefined && maxRaw !== "" ? Number(maxRaw) : null;

    let visibleCount = 0;
    for (const row of rows) {
      const searchHay = (row.dataset.search || "").toLowerCase();
      const rowStatus = row.dataset.status || "";
      const rowCheck = row.dataset.check || "";
      const rowDate = row.dataset.date || "";
      const rowAmount = row.dataset.amount !== undefined && row.dataset.amount !== "" ? Number(row.dataset.amount) : null;

      let match = true;
      if (q && !searchHay.includes(q)) match = false;
      if (match && status && rowStatus !== status) match = false;
      if (match && checkState && rowCheck !== checkState) match = false;
      if (match && dateOn && rowDate !== dateOn) match = false;
      if (match && minAmount !== null && rowAmount !== null && rowAmount < minAmount) match = false;
      if (match && maxAmount !== null && rowAmount !== null && rowAmount > maxAmount) match = false;

      row.hidden = !match;
      if (match) visibleCount += 1;
    }

    if (tableWrap) tableWrap.hidden = visibleCount === 0;
    if (emptyState) emptyState.hidden = visibleCount !== 0;
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    applyFilters();
  });

  for (const field of form.querySelectorAll("input, select")) {
    field.addEventListener("input", applyFilters);
    field.addEventListener("change", applyFilters);
  }

  const resetBtn = form.querySelector("[data-filter-reset]");
  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      form.reset();
      applyFilters();
    });
  }

  const exportBtn = form.querySelector(`[data-export-csv="${key}"]`);
  if (exportBtn) {
    exportBtn.addEventListener("click", () => {
      const headers = [...table.querySelectorAll("thead th")].map((th) => th.textContent.trim());
      const visibleRows = rows.filter((row) => !row.hidden);
      const csvRows = [headers, ...visibleRows.map((row) =>
        [...row.querySelectorAll("td")].map((td) => td.textContent.replace(/\s+/g, " ").trim())
      )];
      const csv = csvRows
        .map((cols) => cols.map((val) => `"${val.replace(/"/g, '""')}"`).join(";"))
        .join("\r\n");
      const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${key}.csv`;
      document.body.append(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    });
  }
}
