(() => {
    // Переключение видимости пароля по кнопке «Показать»/«Скрыть».
    document.querySelectorAll('[data-toggle-password]').forEach((button) => {
        button.addEventListener('click', () => {
            const input = document.getElementById(button.dataset.togglePassword);
            if (!input) return;
            const show = input.type === 'password';
            input.type = show ? 'text' : 'password';
            button.textContent = show ? 'Скрыть' : 'Показать';
        });
    });
    // Счётчик символов отображаемого имени.
    const nameInput = document.getElementById('full_name');
    const counter = document.getElementById('full-name-counter');
    if (nameInput && counter) {
        const update = () => { counter.textContent = `${nameInput.value.length}/100`; };
        nameInput.addEventListener('input', update);
        update();
    }
})();
