for (const form of document.querySelectorAll("form[data-confirm]")) {
  form.addEventListener("submit", (event) => {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
}

for (const button of document.querySelectorAll("[data-copy]")) {
  button.addEventListener("click", async () => {
    const field = document.getElementById(button.dataset.copy);
    field.select();
    try {
      await navigator.clipboard.writeText(field.value);
      button.textContent = "Kopiert";
    } catch {
      button.textContent = "Markiert";
    }
  });
}

if (document.body.hasAttribute("data-refresh")) {
  let editing = false;
  document.addEventListener("input", () => { editing = true; });
  window.setInterval(() => {
    const focused = document.activeElement?.matches("input, select, button, summary");
    if (!editing && !focused && document.visibilityState === "visible") window.location.reload();
  }, 8000);
}
