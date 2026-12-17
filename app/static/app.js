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

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  event.preventDefault();
  if (form.dataset.submitting) return;
  form.dataset.submitting = "true";
  const button = form.querySelector('button[type="submit"]');
  if (button) {
    button.dataset.originalText = button.textContent;
    button.textContent = "Отправляем…";
    button.setAttribute("aria-busy", "true");
  }
  if (!window.location.pathname.startsWith("/__space/backend/")) {
    form.submit();
    return;
  }
  try {
    const response = await fetch(new URL(form.getAttribute("action"), window.location.href), {
      method: form.method || "POST",
      body: new FormData(form),
      credentials: "same-origin",
      referrerPolicy: "origin",
    });
    const html = await response.text();
    history.pushState({}, "", response.url);
    document.open();
    document.write(html);
    document.close();
  } catch (_) {
    form.dataset.submitting = "";
    if (button) {
      button.textContent = button.dataset.originalText || "Повторить";
      button.removeAttribute("aria-busy");
    }
    alert("Сервер недоступен. Проверьте соединение и повторите операцию.");
  }
});
