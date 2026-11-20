// Общая логика форм добавления и редактирования задачи:
// переключение режима «Программа/Функция», вставка примеров тестов и бланка.
// Работает на обеих страницах: в add_task поле вывода обёрнуто в
// #expected-output-field и обязательно, пока пусты тесты; в edit_task
// обязательность не задаётся, а обёртка ищется как ближайший .field.
(() => {
    const mode = document.getElementById('execution_mode');
    const settings = document.getElementById('function-settings');
    const expectedWrap = document.getElementById('expected-output-field');
    const expectedField = expectedWrap || document.getElementById('expected_output').closest('.field');
    const expected = document.getElementById('expected_output');
    const tests = document.getElementById('test_cases_json');
    if (!mode || !settings || !tests) return;

    const programExample = '[\n  {\n    "input": "2 3",\n    "expected": "5",\n    "visibility": "public",\n    "points": 1\n  },\n  {\n    "input": "10 -4",\n    "expected": "6",\n    "visibility": "hidden",\n    "points": 2\n  }\n]';
    const functionExample = '[\n  {\n    "args": [2, 3],\n    "expected": 5,\n    "visibility": "public",\n    "points": 1\n  },\n  {\n    "args": [-1, 1],\n    "expected": 0,\n    "visibility": "hidden",\n    "points": 2\n  }\n]';

    function update() {
        const isFunction = mode.value === 'function';
        settings.hidden = !isFunction;
        if (expectedField) expectedField.hidden = isFunction;
        if (expected && expectedWrap) {
            expected.required = !isFunction && !tests.value.trim();
        }
        tests.placeholder = isFunction
            ? '[{"args":[2,3],"expected":5,"visibility":"public","points":1}]'
            : '[{"input":"2 3","expected":"5","visibility":"public","points":1}]';
    }

    const onClick = (id, handler) => {
        const element = document.getElementById(id);
        if (element) element.addEventListener('click', handler);
    };

    onClick('fill-program-example', () => {
        mode.value = 'program';
        tests.value = programExample;
        update();
        tests.focus();
    });
    onClick('fill-function-example', () => {
        mode.value = 'function';
        document.getElementById('function_name').value = 'add_numbers';
        document.getElementById('function_parameters').value = '["a", "b"]';
        document.getElementById('return_type').value = 'number';
        tests.value = functionExample;
        update();
        tests.focus();
    });

    const quizField = document.getElementById('quiz_json');
    const quizExample = '[\n  {\n    "text": "Как выглядят условные операторы в Python?",\n    "options": ["if, else, then", "if, else", "elif, elthen"],\n    "correct_option": 1,\n    "points": 1\n  }\n]';
    const fillQuizExample = () => {
        quizField.value = quizExample;
        quizField.focus();
    };
    // Кнопки-примеры бланка есть не во всех вариантах формы — подключаем мягко.
    if (quizField) {
        onClick('fill-quiz-example', fillQuizExample);
        onClick('fill-quiz-help-example', fillQuizExample);
    }

    mode.addEventListener('change', update);
    if (expectedWrap) tests.addEventListener('input', update);
    update();
})();
