// Drag-and-drop сортировка задач: новый порядок уходит на сервер после отпускания строки.
(() => {
    const list = document.getElementById('task-list');
    if (!list) return;
    const csrfInput = list.querySelector('[name="csrfmiddlewaretoken"]');
    const csrf = csrfInput ? csrfInput.value : '';
    const rows = () => Array.from(list.querySelectorAll('article.task-row'));
    if (rows().length < 2) return;

    let dragging = null;
    rows().forEach((row) => {
        row.draggable = true;
        // Не начинаем перетаскивание с кнопок и ссылок, чтобы не мешать им работать.
        row.addEventListener('dragstart', (event) => {
            if (event.target.closest('a, button, form')) {
                event.preventDefault();
                return;
            }
            dragging = row;
            row.classList.add('dragging');
            event.dataTransfer.effectAllowed = 'move';
        });
        row.addEventListener('dragend', () => {
            if (!dragging) return;
            dragging = null;
            rows().forEach((item) => item.classList.remove('dragging', 'drag-over'));
            saveOrder();
        });
        row.addEventListener('dragover', (event) => {
            if (!dragging || dragging === row) return;
            event.preventDefault();
            rows().forEach((item) => item.classList.remove('drag-over'));
            row.classList.add('drag-over');
        });
        row.addEventListener('drop', (event) => {
            event.preventDefault();
            if (!dragging || dragging === row) return;
            list.insertBefore(dragging, row);
        });
    });

    async function saveOrder() {
        const orderedIds = rows().map((item) => Number(item.dataset.taskId));
        try {
            const response = await fetch(list.dataset.reorderUrl, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrf,
                    'X-Requested-With': 'XMLHttpRequest'
                },
                body: JSON.stringify({ task_ids: orderedIds })
            });
            if (!response.ok) throw new Error('order rejected');
        } catch (error) {
            window.alert('Не удалось сохранить порядок задач. Обновите страницу и попробуйте снова.');
        }
    }
})();
