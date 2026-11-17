// Переключение оформления (светлая/тёмная тема). Режим хранится в
// localStorage и дублируется в cookie ui_theme, поэтому сервер может
// отрисовать нужную тему сразу. «Авто» больше нет: по умолчанию светлая.
(function () {
    var root = document.documentElement;
    var STORAGE_KEY = "theme";
    var COOKIE_NAME = "ui_theme";
    var MODES = ["light", "dark"];
    var LABELS = { light: "Светлое", dark: "Тёмное" };
    var ICONS = { light: "☀️", dark: "🌙" };

    function readStored() {
        var value = null;
        try { value = localStorage.getItem(STORAGE_KEY); } catch (e) {}
        // Ранее сохранённый режим "auto" больше не поддерживается.
        if (value === "auto") value = "light";
        return MODES.indexOf(value) === -1 ? "light" : value;
    }

    function nextMode(mode) {
        return mode === "dark" ? "light" : "dark";
    }

    function writeCookie(mode) {
        // В cookie попадает только строка из белого списка MODES.
        var maxAge = 31536000; // год: настройка интерфейса не является секретом
        var secure = location.protocol === "https:" ? "; Secure" : "";
        document.cookie = COOKIE_NAME + "=" + mode + "; Max-Age=" + maxAge + "; Path=/; SameSite=Lax" + secure;
    }

    function paint(mode) {
        root.dataset.themeMode = mode;
        root.dataset.theme = mode;
        // Сервер рисует data-theme и на <body>: без синхронизации атрибут
        // body[data-theme="light"] перекрыл бы переменные от <html>.
        if (document.body) document.body.dataset.theme = mode;
        var buttons = document.querySelectorAll(".theme-fab");
        for (var i = 0; i < buttons.length; i++) {
            var icon = buttons[i].querySelector(".theme-fab-icon");
            var hidden = buttons[i].parentNode.querySelector("input[name=mode]");
            if (icon) icon.textContent = ICONS[mode];
            if (hidden) hidden.value = nextMode(mode);
            buttons[i].setAttribute("aria-label", "Оформление: " + LABELS[mode].toLowerCase() + ", нажмите для переключения");
        }
    }

    // Мгновенная смена темы с анимацией: иконка прокручивается, а цвета
    // страницы плавно переходят благодаря классу theme-animating на <html>.
    function animateSwitch(form, mode) {
        var icon = form.querySelector(".theme-fab-icon");
        if (icon) {
            icon.classList.remove("theme-icon-spin");
            void icon.offsetWidth; // перезапуск CSS-анимации
            icon.classList.add("theme-icon-spin");
        }
        root.classList.add("theme-animating");
        paint(mode);
        window.setTimeout(function () { root.classList.remove("theme-animating"); }, 420);
    }

    var mode = readStored();
    paint(mode);

    // Всплывающие сообщения гаснут и убираются через несколько секунд.
    var flashMessages = document.querySelectorAll(".message");
    for (var f = 0; f < flashMessages.length; f++) {
        (function (el) {
            window.setTimeout(function () {
                el.style.transition = "opacity .4s ease";
                el.style.opacity = "0";
                window.setTimeout(function () { el.style.display = "none"; }, 420);
            }, 5000);
        })(flashMessages[f]);
    }

    // Клик по кнопке меняет тему мгновенно и с анимацией, а выбор уходит на
    // сервер фоновым POST-запросом с CSRF-токеном, без перезагрузки страницы.
    // Данные формы собираются до animateSwitch(): paint() проставляет в
    // скрытое поле уже следующий режим.
    document.addEventListener("submit", function (event) {
        var form = event.target.closest ? event.target.closest(".theme-form") : null;
        if (!form) return;
        var input = form.querySelector("input[name=mode]");
        var next = input ? input.value : "light";
        if (MODES.indexOf(next) === -1) return;
        try { localStorage.setItem(STORAGE_KEY, next); } catch (e) {}
        writeCookie(next);
        var data = window.FormData ? new FormData(form) : null;
        animateSwitch(form, next);
        if (window.fetch && data) {
            event.preventDefault();
            fetch(form.action, { method: "POST", body: data, credentials: "same-origin" }).catch(function () {
                if (input) input.value = next;
                form.submit(); // сеть недоступна — обычная отправка формы
            });
        }
    });
})();
