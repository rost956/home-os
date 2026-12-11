(() => {
    const form = document.getElementById('askAssistant');
    const field = form.elements.question;
    const submit = form.querySelector('[type=submit]');
    const modes = form.querySelector('fieldset');
    const dialogue = document.getElementById('dialogue');
    const examples = document.getElementById('examples');
    const suggestions = document.getElementById('suggestions');
    const clear = document.getElementById('clearDialogue');
    const choices = {
        general: {
            note: 'Без доступа к записям. Помню одну предыдущую реплику до ухода со страницы.',
            prompts: ['Составь список покупок для пикника на четверых', 'Как убрать квартиру за 30 минут?', 'Что приготовить из риса и овощей?']
        },
        finance: {
            note: 'Каждый вопрос отдельно. Расчёты по доступным вам спискам выполняет Home OS.',
            prompts: ['Сколько потрачено в этом месяце?', 'Какие категории расходов самые большие?', 'Сколько я потратил вчера?']
        },
        recipes: {
            note: 'Каждый вопрос отдельно. Поиск по вашим рецептам.',
            prompts: ['Что приготовить из курицы?', 'Найди рецепты до 30 минут', 'Какие блюда я давно не готовил?']
        }
    };
    let previous = null;
    function reset() {
        previous = null;
        dialogue.replaceChildren();
        examples.hidden = false;
        clear.hidden = true;
        const mode = form.elements.mode.value;
        document.getElementById('modeNote').textContent = choices[mode].note;
        field.maxLength = mode === 'general' ? 1200 : 500;
        field.minLength = mode === 'general' ? 1 : 3;
        field.value = '';
        field.setCustomValidity('');
        suggestions.replaceChildren();
        for (const prompt of choices[mode].prompts) {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = prompt;
            button.addEventListener('click', () => {
                field.value = prompt;
                field.setCustomValidity('');
                field.focus();
            });
            suggestions.append(button);
        }
    }
    function line(kind, text) {
        const element = document.createElement('div');
        element.className = 'assistant-' + kind;
        element.textContent = text;
        dialogue.append(element);
        return element;
    }
    function addSources(reply, data) {
        const source = data.result?.data;
        if (!source) return;
        if (data.tool === 'get_finance_summary') {
            const totals = document.createElement('div');
            totals.className = 'assistant-totals';
            const date = value => value.split('-').reverse().join('.');
            const first = date(source.period.start);
            const last = date(source.period.actual_end);
            const heading = document.createElement('strong');
            heading.textContent = 'Home OS · ' + (first === last ? first : first + ' — ' + last);
            totals.append(heading);
            const currency = new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB', minimumFractionDigits: 0});
            for (const [key, label] of [['income', 'Доходы'], ['expenses', 'Траты'], ['balance', 'Баланс']]) {
                const row = document.createElement('div');
                const value = document.createElement('b');
                value.textContent = currency.format(source[key]);
                row.append(label, value);
                totals.append(row);
            }
            reply.append(totals);
        }
        const recipes = source.candidates || source.entries || (source.recipe ? [source.recipe] : []);
        for (const id of data.recipe_ids || []) {
            const matched = recipes.find(recipe => recipe.recipe_id === id);
            if (!matched || !Number.isSafeInteger(id) || id <= 0) continue;
            const link = document.createElement('a');
            link.href = '/recipes/' + id;
            link.textContent = matched.title + ' →';
            reply.append(link);
        }
    }
    modes.addEventListener('change', reset);
    clear.addEventListener('click', reset);
    field.addEventListener('input', () => field.setCustomValidity(''));
    field.addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && !matchMedia('(pointer: coarse)').matches) {
            event.preventDefault();
            if (!submit.disabled) form.requestSubmit();
        }
    });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (submit.disabled) return;
        const question = field.value.trim();
        const mode = form.elements.mode.value;
        if (question.length < field.minLength || question.length > field.maxLength) {
            field.setCustomValidity('Проверьте длину вопроса');
            field.reportValidity();
            return;
        }
        examples.hidden = true;
        modes.disabled = submit.disabled = clear.disabled = field.readOnly = true;
        field.value = '';
        const asked = line('question', question);
        const reply = line('answer', 'Готовлю ответ…');
        reply.classList.add('pending');
        reply.scrollIntoView({block: 'nearest'});
        const payload = {question};
        if (mode === 'general' && previous) payload.previous = previous;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 175000);
        try {
            const response = await fetch('/api/ai/' + mode + '/questions', {
                method: 'POST', headers: {'Content-Type':'application/json'},
                body: JSON.stringify(payload), signal: controller.signal, cache: 'no-store'
            });
            if (response.redirected) throw new Error('Войдите заново, чтобы продолжить.');
            if (!response.ok) {
                const errors = {
                    403: 'Доступ выключен. Проверьте разрешения.',
                    413: 'Сократите вопрос или очистите диалог.',
                    422: 'Уточните формулировку вопроса.',
                    502: 'Помощник не разобрал запрос. Попробуйте спросить иначе.',
                    503: 'Модель занята или недоступна. Попробуйте чуть позже.',
                    504: 'Модель не успела ответить. Попробуйте более короткий вопрос.'
                };
                throw new Error(errors[response.status] || 'Не удалось получить ответ. Попробуйте ещё раз.');
            }
            const data = await response.json();
            reply.textContent = data.answer + (data.truncated ? '\n\nОтвет достиг ограничения длины.' : '');
            if (mode === 'general') previous = {question, answer: data.answer.slice(0, 2800)};
            addSources(reply, data);
        } catch (error) {
            asked.remove();
            field.value = question;
            reply.classList.add('form-error');
            reply.textContent = error.name === 'Error' ? error.message : 'Связь прервалась. Вопрос можно отправить ещё раз.';
        } finally {
            clearTimeout(timeout);
            reply.classList.remove('pending');
            clear.hidden = false;
            modes.disabled = submit.disabled = clear.disabled = field.readOnly = false;
            reply.scrollIntoView({block: 'nearest'});
        }
    });
    reset();
})();
