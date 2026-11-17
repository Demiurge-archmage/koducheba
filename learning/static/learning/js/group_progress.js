// Показать/скрыть форму комментария по кнопке в ячейке таблицы.
document.querySelectorAll('[data-comment-toggle]').forEach((button) => {
    button.addEventListener('click', () => {
        const form = document.getElementById(button.dataset.commentToggle);
        if (form) form.hidden = !form.hidden;
    });
});
