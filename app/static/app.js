document.addEventListener("input", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || !input.matches("[data-money]")) return;
  if (!input.value.includes(",")) return;
  const position = input.selectionStart;
  input.value = input.value.replaceAll(",", ".");
  if (position !== null) input.setSelectionRange(position, position);
});

document.addEventListener("click", (event) => {
  if (event.target.closest("[data-print]")) window.print();
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  if (form.dataset.submitting) {
    event.preventDefault();
    return;
  }
  form.dataset.submitting = "true";
  const button = form.querySelector('button[type="submit"]');
  if (button) {
    button.dataset.originalText = button.textContent;
    button.textContent = "Отправляем…";
    button.setAttribute("aria-busy", "true");
  }
});
