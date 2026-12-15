import { setHiddenInputs } from '../../../openlibrary/components/IdentifiersInput/utils/utils.js';

describe('setHiddenInputs', () => {
    test('stores identifier values as text, never as markup', () => {
        const output = document.createElement('div');
        output.innerHTML = '<input name="stale">';
        const payload = '"><img src=x onerror="alert(1)">';

        setHiddenInputs(output, [
            ['edition--identifiers--0--name', 'isbn_10'],
            ['edition--identifiers--0--value', payload]
        ]);

        expect(output.querySelector('img')).toBeNull();
        const inputs = [...output.children];
        expect(inputs.map(input => [input.tagName, input.type, input.name, input.value])).toEqual([
            ['INPUT', 'hidden', 'edition--identifiers--0--name', 'isbn_10'],
            ['INPUT', 'hidden', 'edition--identifiers--0--value', payload]
        ]);
    });
});
