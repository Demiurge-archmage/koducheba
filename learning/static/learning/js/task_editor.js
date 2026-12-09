// Логика редактора задачи: сохранение/сброс/проверка кода, опрос статуса
// проверки и тестовый бланк. URL и флаги приходят из шаблона через
// window.EDITOR_CONFIG (см. {% block scripts %} в task_editor.html).
(() => {
  "use strict";

  const CONFIG = window.EDITOR_CONFIG || {};

  document.querySelectorAll("[data-action='history-back']").forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      history.back();
    });
  });

  const taskId = JSON.parse(document.getElementById("task-id").textContent);
  const form = document.getElementById("code-form");
  const codeInput = document.getElementById("code");
  const checkButton = document.getElementById("check-button");
  const saveButton = document.getElementById("save-button");
  const resetButton = document.getElementById("reset-button");
  const editorStatus = document.getElementById("editor-status");
  const resultsSection = document.getElementById("results-section");
  const resultsTitle = document.getElementById("results-title");
  const resultsSummary = document.getElementById("results-summary");
  const resultsList = document.getElementById("results-list");

  // Общий помощник fetch: CSRF, JSON и единая обработка ошибок (js/core.js).
  const { apiFetch } = window.LearningCore;

  const languageInput = document.getElementById("language");

  // Редактор кода: CodeMirror (нумерация строк, подсветка синтаксиса,
  // автодополнение). Текстarea остаётся источником истины — CodeMirror
  // синхронизирует её значение, остальной код страницы не меняется.
  // Если статика редактора не загрузилась, работает обычное поле ввода.
  const CM_MODES = {
    python: "python",
    javascript: "javascript",
    java: "text/x-java",
    csharp: "text/x-csharp",
    cpp: "text/x-c++src",
    rust: "rust",
  };
  let cmEditor = null;
  if (window.CodeMirror) {
    const initialLanguage = languageInput ? languageInput.value : "python";
    const isDark = () => document.documentElement.dataset.theme === "dark";
    cmEditor = window.CodeMirror.fromTextArea(codeInput, {
      mode: CM_MODES[initialLanguage] || "python",
      theme: isDark() ? "material-darker" : "default",
      lineNumbers: true,
      indentUnit: 4,
      tabSize: 4,
      indentWithTabs: false,
      matchBrackets: true,
      autoCloseBrackets: true,
      placeholder: codeInput.placeholder,
      extraKeys: {
        // Ctrl+Пробел — автодополнение из слов текущего кода.
        "Ctrl-Space": "autocomplete",
        // Tab всё так же вставляет четыре пробела.
        Tab: (cm) => {
          if (cm.somethingSelected()) {
            cm.indentSelection("add");
          } else {
            const indent = "    ";
            const pos = cm.getCursor();
            cm.replaceSelection(indent);
            cm.setCursor({ line: pos.line, ch: pos.ch + indent.length });
          }
        },
      },
    });
    if (window.CodeMirror.hint && window.CodeMirror.hint.anyword) {
      cmEditor.on("inputRead", (cm, change) => {
        // Подсказки по мере ввода: только для «словесных» изменений,
        // чтобы не дёргать список на каждый Enter или пробел.
        if (!change || change.text.length !== 1 || !/[\wа-яА-Я]/.test(change.text[0])) return;
        if (cm.state.completionActive) return;
        const token = cm.getTokenAt(cm.getCursor());
        if (!token || (token.string || "").length < 2) return;
        cm.showHint({ hint: window.CodeMirror.hint.anyword, completeSingle: false });
      });
    }
    cmEditor.on("change", () => {
      // fromTextArea не копирует содержимое в textarea автоматически —
      // делаем это вручную, чтобы остальной код читал актуальное значение.
      cmEditor.save();
      dirty = true;
    });
    // Смена языка задачи переключает подсветку синтаксиса.
    if (languageInput) {
      languageInput.addEventListener("change", () => {
        cmEditor.setOption("mode", CM_MODES[languageInput.value] || "python");
        cmEditor.focus();
      });
    }
    // Следим за сменой светлой/тёмной темы и перекрашиваем редактор.
    const themeObserver = new MutationObserver(() => {
      cmEditor.setOption("theme", isDark() ? "material-darker" : "default");
    });
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }

  // Отслеживание несохранённых изменений: при уходе со страницы браузер
  // покажет подтверждение, пока код изменён и не сохранён.
  let dirty = false;
  codeInput.addEventListener("input", () => {
    dirty = true;
  });
  window.addEventListener("beforeunload", (event) => {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });

  const setStatus = (text, state = "pending") => {
    editorStatus.textContent = text;
    editorStatus.className = "status " + state;
  };

  const setBusy = (busy) => {
    checkButton.disabled = busy;
    saveButton.disabled = busy;
    if (resetButton) resetButton.disabled = busy || !codeInput.value;
  };

  saveButton.addEventListener("click", async () => {
    saveButton.disabled = true;
    setStatus("Сохранение…");
    try {
      await apiFetch(CONFIG.urls.save, {
        method: "POST",
        body: { task_id: taskId, code: codeInput.value },
      });
      dirty = false;
      setStatus("Код сохранён", "done");
    } catch (error) {
      setStatus("Не удалось сохранить", "pending");
      window.alert(error.message);
    } finally {
      saveButton.disabled = false;
    }
  });

  // «Начать заново» очищает редактор и удаляет сохранённый код на сервере.
  // Отметка о выполнении задачи при этом сохраняется.
  if (resetButton) {
    resetButton.addEventListener("click", async () => {
      if (!window.confirm("Очистить редактор и удалить сохранённый код? Отметка о выполнении сохранится.")) return;
      resetButton.disabled = true;
      try {
        await apiFetch(CONFIG.urls.reset, { method: "POST", body: { task_id: taskId } });
        codeInput.value = "";
        if (cmEditor) cmEditor.setValue("");
        dirty = false;
        setStatus("Редактор очищен. Можно начинать заново.", "pending");
      } catch (error) {
        window.alert(error.message);
        resetButton.disabled = false;
      }
    });
  }

  let renderResults = (data) => {
    const results = Array.isArray(data.results) ? data.results : [];
    const passedCount = results.filter((item) => item.passed).length;
    resultsTitle.textContent = data.all_passed ? "Все проверки пройдены" : "Есть ошибки";
    resultsSummary.textContent =
      "Баллы: " +
      (data.score ?? passedCount) +
      " из " +
      (data.max_score ?? results.length) +
      ". Успешно: " +
      passedCount +
      " из " +
      results.length +
      ".";
    setStatus(data.all_passed ? "Решение принято" : "Нужно исправить", data.all_passed ? "done" : "pending");
    resultsList.replaceChildren();
    results.forEach((item) => {
      const card = document.createElement("article");
      card.className = "result-card " + (item.passed ? "pass" : "fail");
      const heading = document.createElement("h3");
      heading.textContent = "Тест " + item.test_number + (item.passed ? " — пройден" : " — не пройден");
      card.appendChild(heading);
      if (item.visibility === "hidden") {
        const hiddenNote = document.createElement("p");
        hiddenNote.className = "muted";
        hiddenNote.textContent = "Скрытый тест: подробности недоступны.";
        card.appendChild(hiddenNote);
      } else if (Object.prototype.hasOwnProperty.call(item, "expected")) {
        const expectedLabel = document.createElement("strong");
        expectedLabel.textContent = "Ожидаемый результат";
        card.appendChild(expectedLabel);
        const expected = document.createElement("pre");
        expected.textContent =
          item.expected == null
            ? "null"
            : typeof item.expected === "string"
              ? item.expected
              : JSON.stringify(item.expected);
        card.appendChild(expected);
        const outputLabel = document.createElement("strong");
        outputLabel.textContent = "Фактический результат";
        card.appendChild(outputLabel);
        const output = document.createElement("pre");
        output.textContent =
          item.output == null ? "null" : typeof item.output === "string" ? item.output : JSON.stringify(item.output);
        card.appendChild(output);
      }
      resultsList.appendChild(card);
    });
    if (data.all_passed && data.new_completion) {
      resultsSummary.textContent += " Задача отмечена как выполненная.";
      // Разблокируем «Следующая задача» без перезагрузки страницы.
      const lockedNext = document.querySelector("[data-next-task][disabled]");
      if (lockedNext && lockedNext.dataset.nextTask) {
        const link = document.createElement("a");
        link.className = "button task-nav-button task-nav-next";
        link.href = lockedNext.dataset.nextTask;
        link.textContent = "Следующая задача →";
        lockedNext.replaceWith(link);
      }
    }
  };

  const pollSubmission = async (submissionId) => {
    const url = CONFIG.urls.submissionStatus.replace("/0", "/" + submissionId);
    const deadline = Date.now() + 240000;
    const startedAt = Date.now();
    let lastShownSecond = -1;
    while (Date.now() < deadline) {
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
      const data = await apiFetch(url);
      if (data.status === "completed") return data;
      if (data.status === "failed") throw new Error(data.error || "Исполнитель не смог проверить решение.");
      const elapsed = Math.floor((Date.now() - startedAt) / 1000);
      if (elapsed !== lastShownSecond) {
        lastShownSecond = elapsed;
        const waiting = data.status === "running" ? "Выполняется…" : "В очереди…";
        editorStatus.innerHTML = '<span class="spin" aria-hidden="true">⏳</span> ' + waiting + " (" + elapsed + " с)";
      }
    }
    throw new Error("Проверка занимает слишком много времени. Обновите страницу немного позже.");
  };

  checkButton.addEventListener("click", async () => {
    setBusy(true);
    setStatus("Отправка в очередь…");
    resultsSection.hidden = false;
    resultsTitle.textContent = "Результат проверки";
    resultsSummary.textContent = "Решение поставлено в очередь…";
    resultsList.replaceChildren();
    try {
      const queued = await apiFetch(CONFIG.urls.check, {
        method: "POST",
        body: { task_id: taskId, code: codeInput.value, language: languageInput.value },
      });
      const data = await pollSubmission(queued.submission_id);
      // Проверка сохраняет код на сервере — несохранённых изменений больше нет.
      dirty = false;
      renderResults(data);
    } catch (error) {
      setStatus("Ошибка проверки", "pending");
      resultsTitle.textContent = "Не удалось проверить решение";
      resultsSummary.textContent = error.message;
    } finally {
      setBusy(false);
    }
  });

  // Удобное поведение редактора: Tab вставляет четыре пробела.
  codeInput.addEventListener("keydown", (event) => {
    if (event.key === "Tab") {
      event.preventDefault();
      const start = codeInput.selectionStart;
      const end = codeInput.selectionEnd;
      codeInput.setRangeText("    ", start, end, "end");
    }
  });

  // Тестовый бланк: отправка ответов и подсветка результатов.
  const quizSection = document.getElementById("quiz-section");
  const quizBody = document.getElementById("quiz-body");
  const quizLockedNote = document.getElementById("quiz-locked-note");
  const quizForm = document.getElementById("quiz-form");
  const quizSubmitButton = document.getElementById("quiz-submit-button");
  const quizResult = document.getElementById("quiz-result");
  const quizScoreBadge = document.getElementById("quiz-score-badge");

  const paintQuizAnswers = (answers) => {
    document.querySelectorAll(".quiz-question").forEach((block) => {
      const chosen = answers[String(block.dataset.questionId)];
      if (chosen === undefined || chosen === null) return;
      const input = block.querySelector('input[value="' + chosen + '"]');
      if (input) input.checked = true;
    });
  };

  const markQuizOptions = (answers, key) => {
    document.querySelectorAll(".quiz-question").forEach((block) => {
      const correctIndex = key ? key[block.dataset.questionId] : undefined;
      block.querySelectorAll(".quiz-option").forEach((label) => {
        label.classList.remove("correct", "wrong");
        const optionIndex = Number(label.dataset.optionIndex);
        const chosen = Number(answers[block.dataset.questionId]) === optionIndex;
        if (chosen && correctIndex !== undefined) {
          label.classList.add(optionIndex === Number(correctIndex) ? "correct" : "wrong");
        } else if (!chosen && optionIndex === Number(correctIndex)) {
          label.classList.add("correct");
        }
      });
    });
  };

  if (quizSection && quizForm) {
    let quizKey = {};
    try {
      quizKey = JSON.parse(document.getElementById("quiz-answer-key").textContent);
    } catch (_) {
      quizKey = {};
    }
    const teacherView = Object.keys(quizKey).length > 0;

    if (CONFIG.hasPrevQuiz) {
      const previousAnswers = JSON.parse(document.getElementById("quiz-answers-prev").textContent);
      paintQuizAnswers(previousAnswers);
      markQuizOptions(previousAnswers, teacherView ? quizKey : null);
    }

    quizForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const answers = {};
      new FormData(quizForm).forEach((value, name) => {
        if (name.startsWith("quiz_")) answers[name.slice(5)] = Number(value);
      });
      const total = document.querySelectorAll(".quiz-question").length;
      if (Object.keys(answers).length < total) {
        window.alert("Ответьте на все вопросы бланка (" + Object.keys(answers).length + " из " + total + ").");
        return;
      }
      quizSubmitButton.disabled = true;
      quizResult.hidden = false;
      quizResult.textContent = "Отправляем ответы…";
      try {
        const data = await apiFetch(CONFIG.urls.quiz, { method: "POST", body: { answers } });
        quizResult.textContent =
          "Результат: " +
          data.score +
          " из " +
          data.max_score +
          " баллов. " +
          (data.passed ? "Бланк пройден полностью." : "Ответьте на остальные вопросы — бланк можно пересдать.");
        if (quizScoreBadge) {
          quizScoreBadge.textContent = data.score + " из " + data.max_score;
          quizScoreBadge.className = "status " + (data.passed ? "done" : "pending");
        }
        markQuizOptions(answers, teacherView ? quizKey : null);
      } catch (error) {
        quizResult.textContent = error.message;
      } finally {
        quizSubmitButton.disabled = false;
      }
    });
  }

  // Разблокировка бланка сразу после успешной проверки решения — без перезагрузки страницы.
  const unlockQuiz = () => {
    if (!quizBody || quizBody.hidden === false) return;
    quizBody.hidden = false;
    if (quizLockedNote) quizLockedNote.remove();
  };

  const originalRenderResults = renderResults;
  renderResults = (data) => {
    originalRenderResults(data);
    if (data.all_passed && data.new_completion) unlockQuiz();
  };
})();
