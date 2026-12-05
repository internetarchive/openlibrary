/**
 * Adds and removes rows in an edit form. Template input names are the suffixes
 * of the submitted field names, such as "author--key".
 */
export function initRepeater(container, { fieldPrefix, validate, render }) {
    const { id } = container;
    const form = container.querySelector(`#${id}-form`);
    const display = container.querySelector(`#${id}-display`);
    const template = container.querySelector(`#${id}-template`);
    const rowPrefix = `${id}--`;
    let nextIndex = 0;
    for (const row of display.children) {
        if (row.id.startsWith(rowPrefix)) {
            nextIndex = Math.max(nextIndex, Number(row.id.slice(rowPrefix.length)) + 1);
        }
    }

    container.addEventListener('click', event => {
        const add = event.target.closest('.repeat-add');
        if (add) {
            event.preventDefault();
            const data = {};
            for (const field of form.querySelectorAll('input[name], select[name], textarea[name]')) {
                data[field.name] = field.value.trim();
            }
            if (!validate(data)) return;

            const row = template.content.firstElementChild.cloneNode(true);
            const index = nextIndex++;
            row.id = `${rowPrefix}${index}`;
            for (const element of row.querySelectorAll('[data-repeat-text]')) {
                element.textContent = data[element.dataset.repeatText];
            }
            for (const input of row.querySelectorAll('input[type="hidden"][name]')) {
                const field = input.name;
                input.name = `${fieldPrefix}--${index}--${field}`;
                if (data[field] !== undefined) input.value = data[field];
            }
            render?.(row, data);
            display.append(row);
            container.dispatchEvent(new Event('repeat-add', { bubbles: true }));
            return;
        }

        const row = event.target.closest('.repeat-remove')?.closest('.repeat-item');
        if (row?.parentElement === display) {
            event.preventDefault();
            row.remove();
            container.dispatchEvent(new Event('repeat-remove', { bubbles: true }));
        }
    });
}
