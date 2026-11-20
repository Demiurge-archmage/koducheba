// Общий помощник для запросов к JSON API сайта.
// Подключается на всех страницах (base.html) до остальных скриптов.
window.LearningCore = (() => {
    "use strict";

    function getCookie(name) {
        const prefix = name + "=";
        for (const chunk of document.cookie.split(";")) {
            const cookie = chunk.trim();
            if (cookie.startsWith(prefix)) return decodeURIComponent(cookie.slice(prefix.length));
        }
        return "";
    }

    class ApiError extends Error {
        constructor(message, status, data) {
            super(message);
            this.name = "ApiError";
            this.status = status;
            this.data = data;
        }
    }

    // Универсальный запрос: CSRF ставится автоматически для не-GET,
    // тело сериализуется в JSON, если это не FormData/строка.
    // Запрос с телом без явного метода отправляется как POST.
    // Бросает ApiError с сообщением поля error ответа (или общим текстом).
    async function apiFetch(url, { method = "GET", body, headers = {}, signal } = {}) {
        if (body !== undefined && method === "GET") method = "POST";
        const options = {
            method,
            credentials: "same-origin",
            headers: { "Accept": "application/json", ...headers },
            signal,
        };
        if (method !== "GET") options.headers["X-CSRFToken"] = getCookie("csrftoken");
        if (body !== undefined) {
            if (body instanceof FormData) {
                options.body = body;
            } else {
                options.headers["Content-Type"] = "application/json";
                options.body = typeof body === "string" ? body : JSON.stringify(body);
            }
        }
        const response = await fetch(url, options);
        let data = null;
        try {
            data = await response.json();
        } catch (_) {
            // Ответ не JSON: data остаётся null, текст ошибки — общий.
        }
        if (!response.ok) {
            const message = (data && data.error) || ("Ошибка запроса (" + response.status + ").");
            throw new ApiError(message, response.status, data);
        }
        return data;
    }

    return { getCookie, apiFetch, ApiError };
})();
