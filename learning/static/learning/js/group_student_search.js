(() => {
    const form = document.getElementById('student-search-form');
    const input = document.getElementById('q');
    const results = document.getElementById('student-search-results');
    const status = document.getElementById('search-status');
    const csrfForm = document.getElementById('student-search-csrf');
    const submitButton = document.getElementById('search-submit');
    if (!form || !input || !results || !status || !csrfForm) return;

    const searchUrl = form.dataset.searchUrl;
    const csrfInput = csrfForm.querySelector('[name="csrfmiddlewaretoken"]');
    let timer = null;
    let controller = null;
    let requestNumber = 0;

    function showMessage(message) {
        results.replaceChildren();
        const paragraph = document.createElement('p');
        paragraph.className = 'muted';
        paragraph.textContent = message;
        results.appendChild(paragraph);
    }

    function renderResults(items) {
        results.replaceChildren();
        if (!items.length) {
            showMessage('Ученики не найдены, уже состоят в группе или ожидают приглашения.');
            return;
        }

        const fragment = document.createDocumentFragment();
        for (const student of items) {
            const row = document.createElement('div');
            row.className = 'task-row';
            row.style.cssText = 'padding: 14px 0; border-top: 1px solid var(--border);';

            const details = document.createElement('div');
            details.style.cssText = 'flex: 1; min-width: 0;';
            const name = document.createElement('strong');
            name.textContent = student.name;
            const metadata = document.createElement('div');
            metadata.className = 'muted';
            metadata.textContent = `Логин: ${student.username} · ID: ${student.id}`;
            details.append(name, metadata);

            const addForm = document.createElement('form');
            addForm.method = 'post';
            addForm.action = student.add_url;
            const csrf = document.createElement('input');
            csrf.type = 'hidden';
            csrf.name = 'csrfmiddlewaretoken';
            csrf.value = csrfInput ? csrfInput.value : '';
            const userId = document.createElement('input');
            userId.type = 'hidden';
            userId.name = 'user_id';
            userId.value = student.id;
            const button = document.createElement('button');
            button.className = 'button';
            button.type = 'submit';
            button.textContent = 'Пригласить';
            addForm.append(csrf, userId, button);
            row.append(details, addForm);
            fragment.appendChild(row);
        }
        results.appendChild(fragment);
    }

    async function runSearch() {
        const query = input.value.trim();
        const currentRequest = ++requestNumber;
        if (controller) controller.abort();
        if (!query) {
            status.textContent = 'Начните вводить имя, логин или ID — поиск запустится автоматически.';
            results.replaceChildren();
            return;
        }

        controller = new AbortController();
        status.textContent = 'Ищем учеников…';
        try {
            const url = new URL(searchUrl, window.location.href);
            url.searchParams.set('q', query);
            const response = await fetch(url, {
                method: 'GET',
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
                signal: controller.signal,
                credentials: 'same-origin'
            });
            if (!response.ok) throw new Error('Не удалось выполнить поиск.');
            const data = await response.json();
            if (currentRequest !== requestNumber) return;
            renderResults(data.results || []);
            status.textContent = `Найдено: ${(data.results || []).length}`;
        } catch (error) {
            if (error.name === 'AbortError') return;
            if (currentRequest !== requestNumber) return;
            status.textContent = 'Не удалось выполнить поиск. Проверьте соединение или нажмите «Искать».';
        }
    }

    input.addEventListener('input', () => {
        window.clearTimeout(timer);
        timer = window.setTimeout(runSearch, 120);
    });

    // Обычная отправка формы остаётся запасным вариантом без JavaScript.
    form.addEventListener('submit', (event) => {
        event.preventDefault();
        window.clearTimeout(timer);
        runSearch();
    });

    // Отправка приглашения без перезагрузки страницы: форма уходит через fetch,
    // ученик сразу появляется в списке ожидающих приглашений.
    const pendingList = document.getElementById('pending-invitations');
    const pendingEmpty = document.getElementById('pending-empty');
    const pendingCount = document.getElementById('pending-count');

    function addPendingRow(name, invitedAt) {
        if (!pendingList) return;
        const row = document.createElement('div');
        row.className = 'task-row';
        row.style.cssText = 'padding: 12px 0; border-top: 1px solid var(--border);';
        const details = document.createElement('div');
        const strong = document.createElement('strong');
        strong.textContent = name;
        const meta = document.createElement('div');
        meta.className = 'muted';
        meta.textContent = `Отправлено ${invitedAt}`;
        const badge = document.createElement('span');
        badge.className = 'status pending';
        badge.textContent = 'Ожидает ответа';
        details.append(strong, meta);
        row.append(details, badge);
        pendingList.prepend(row);
        if (pendingEmpty) pendingEmpty.hidden = true;
        if (pendingCount) {
            const count = (parseInt(pendingCount.dataset.count, 10) || 0) + 1;
            pendingCount.dataset.count = String(count);
            pendingCount.textContent = `${count} ожидают`;
        }
    }

    results.addEventListener('submit', async (event) => {
        const inviteForm = event.target;
        if (!inviteForm.action || !inviteForm.action.includes('add_student_to_group')) return;
        event.preventDefault();
        const button = inviteForm.querySelector('button[type="submit"]');
        if (button) { button.disabled = true; button.textContent = 'Отправляем…'; }
        try {
            const response = await fetch(inviteForm.action, {
                method: 'POST',
                body: new FormData(inviteForm),
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
                credentials: 'same-origin'
            });
            const data = await response.json().catch(() => null);
            if (!response.ok || !data) throw new Error('request failed');
            status.textContent = data.message;
            const row = inviteForm.closest('.task-row');
            if (row) row.remove();
            if (data.created) addPendingRow(data.student_name, data.invited_at);
        } catch (error) {
            status.textContent = 'Не удалось отправить приглашение. Попробуйте ещё раз.';
            if (button) { button.disabled = false; button.textContent = 'Пригласить'; }
        }
    });

    if (submitButton) submitButton.textContent = 'Искать';
    if (input.value.trim()) runSearch();
})();
