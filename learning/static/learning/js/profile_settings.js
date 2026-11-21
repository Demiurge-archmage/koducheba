(() => {
  // Переключение видимости пароля по кнопке «Показать»/«Скрыть».
  document.querySelectorAll("[data-toggle-password]").forEach((button) => {
    button.addEventListener("click", () => {
      const input = document.getElementById(button.dataset.togglePassword);
      if (!input) return;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.textContent = show ? "Скрыть" : "Показать";
    });
  });
  // Счётчик символов отображаемого имени.
  const nameInput = document.getElementById("full_name");
  const counter = document.getElementById("full-name-counter");
  if (nameInput && counter) {
    const update = () => {
      counter.textContent = `${nameInput.value.length}/100`;
    };
    nameInput.addEventListener("input", update);
    update();
  }
  // Вкладки настроек: кнопки .tab переключают панели .tab-panel.
  // Активная вкладка запоминается в хэше адреса (#devices и т.п.).
  const tabs = document.querySelectorAll(".tab[data-tab]");
  const panels = document.querySelectorAll("[data-tab-panel]");
  if (tabs.length && panels.length) {
    const select = (name, { updateHash = true } = {}) => {
      tabs.forEach((tab) => {
        const active = tab.dataset.tab === name;
        tab.setAttribute("aria-selected", active ? "true" : "false");
        tab.tabIndex = active ? 0 : -1;
      });
      panels.forEach((panel) => {
        panel.hidden = panel.dataset.tabPanel !== name;
      });
      if (updateHash) history.replaceState(null, "", `#${name}`);
    };
    tabs.forEach((tab, index) => {
      tab.addEventListener("click", () => select(tab.dataset.tab));
      tab.addEventListener("keydown", (event) => {
        if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
        event.preventDefault();
        const next = (index + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length;
        tabs[next].focus();
        select(tabs[next].dataset.tab);
      });
    });
    const fromQuery = new URLSearchParams(location.search).get("tab");
    const fromHash = location.hash.slice(1);
    const forced = document.querySelector(".tab-panel [name='code']") ? "account" : null;
    const initial = forced || fromQuery || fromHash;
    const valid = [...tabs].some((tab) => tab.dataset.tab === initial);
    select(valid ? initial : tabs[0].dataset.tab, { updateHash: valid && !forced && !fromQuery });
  }
})();
