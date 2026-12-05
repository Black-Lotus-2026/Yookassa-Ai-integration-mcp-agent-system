for (const form of document.querySelectorAll("form[data-busy]")) {
  const button = form.querySelector('button[type="submit"]');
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

const copy = document.querySelector("[data-copy]");
const link = document.querySelector("[data-demo-link]");
if (copy && link && navigator.clipboard) {
  copy.hidden = false;
  copy.addEventListener("click", async () => {
    const status = document.querySelector("[data-copy-status]");
    try {
      await navigator.clipboard.writeText(link.href);
      status.textContent = "Ссылка скопирована";
    } catch {
      status.textContent = "Откройте демоссылку и скопируйте адрес";
    }
  });
}
