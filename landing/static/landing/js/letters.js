(() => {
    'use strict';
    const form = document.getElementById('letter-form');
    const names = JSON.parse(document.getElementById('tag-names').textContent);
    const ops = JSON.parse(document.getElementById('initial-body').textContent);
    const sample = document.getElementById('sample');
    const preview = document.getElementById('preview');
    const note = document.getElementById('preview-note');
    const file = document.getElementById('preview-file');
    const Delta = Quill.import('delta');

    class Field extends Quill.import('blots/embed') {
        static blotName = 'field';
        static tagName = 'span';
        static className = 'letter-field';

        static create(key) {
            const node = super.create();
            node.dataset.key = key;
            node.textContent = names[key];
            return node;
        }

        static value(node) {
            return node.dataset.key;
        }
    }

    Quill.register(Field);
    const buttons = Array.from(form.querySelectorAll('[data-format]'));
    const editor = new Quill('#editor', {
        formats: ['field', ...buttons.map(button => button.dataset.format)],
        modules: {toolbar: false, history: {userOnly: true}},
        placeholder: 'Напишите письмо…',
    });
    editor.root.setAttribute('aria-label', 'Текст письма');
    editor.root.setAttribute('role', 'textbox');
    editor.root.setAttribute('aria-multiline', 'true');
    editor.setContents(ops, 'silent');
    editor.history.clear();
    let range = {index: editor.getLength() - 1, length: 0};

    function reflectFormats() {
        const active = editor.getFormat(range.index, range.length);
        for (const button of buttons) {
            button.setAttribute('aria-pressed', String(!!active[button.dataset.format]));
        }
    }
    editor.on('selection-change', next => {
        if (next) {
            range = next;
            reflectFormats();
        }
    });
    editor.root.addEventListener('click', event => {
        const node = event.target.closest('.letter-field');
        if (node) editor.setSelection(editor.getIndex(Quill.find(node)), 1, 'user');
    });

    function insert(key) {
        const {index, length} = range;
        const attrs = editor.getFormat(index, length);
        const delta = new Delta().retain(index).delete(length).insert({field: key}, attrs);
        let cursor = index + 1;
        if (key === 'amount') {
            const rest = editor.getContents().ops;
            for (const [field, text] of [['signed', ' · сделка от '], ['due', ' · оплата до ']]) {
                if (!rest.some(op => op.insert.field === field)) {
                    delta.insert(text).insert({field}, attrs);
                    cursor += text.length + 1;
                }
            }
        }
        editor.updateContents(delta, 'user');
        editor.setSelection(cursor, 0, 'user');
    }

    for (const button of form.querySelectorAll('.tools button, .inserts button')) {
        button.addEventListener('mousedown', event => event.preventDefault());
        button.addEventListener('click', () => {
            editor.setSelection(range.index, range.length, 'silent');
            const {format, history} = button.dataset;
            if (format) {
                editor.format(format, !editor.getFormat()[format], 'user');
                reflectFormats();
            } else if (history) {
                editor.history[history]();
            } else {
                insert(button.dataset.insert);
            }
        });
    }

    let timer, sequence = 0;
    function serialize() {
        form.elements.body.value = JSON.stringify(editor.getContents().ops);
    }
    function refresh() {
        const request = ++sequence;
        clearTimeout(timer);
        timer = setTimeout(async () => {
            serialize();
            const data = new URLSearchParams({
                action: 'preview', body: form.elements.body.value,
                revision: form.elements.revision.value,
                csrfmiddlewaretoken: form.elements.csrfmiddlewaretoken.value,
                sample: sample?.value || '',
            });
            try {
                const response = await fetch(location.pathname, {method: 'POST', body: data});
                const result = await response.json();
                if (request !== sequence) return;
                note.textContent = result.error || result.note || '';
                preview.srcdoc = result.html || '';
            } catch {
                if (request === sequence) {
                    note.textContent = 'Не удалось обновить предпросмотр. Проверьте подключение.';
                    preview.srcdoc = '';
                }
            }
        }, 250);
    }
    function attachment() {
        const name = form.elements.document.files[0]?.name ||
            (form.elements.remove?.checked ? '' : file.dataset.existing);
        file.textContent = name ? 'Вложение · ' + name : '';
    }
    editor.on('text-change', refresh);
    sample?.addEventListener('change', refresh);
    form.addEventListener('change', attachment);
    form.addEventListener('submit', serialize);
    document.getElementById('save-letter').disabled = false;
    attachment();
    refresh();
})();
