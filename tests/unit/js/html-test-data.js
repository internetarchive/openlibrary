export const contributorsSample = `
    <div id="roles">
        <div id="role-errors" hidden></div>
        <table>
            <tbody>
                <tr id="roles-form">
                    <td>
                        <select id="select-role" name="role">
                            <option value="">Select role</option>
                            <option>Editor</option>
                        </select>
                    </td>
                    <td><input id="role-name" name="name"></td>
                    <td><button type="button" class="repeat-add">Add</button></td>
                </tr>
            </tbody>
        </table>
        <table>
            <tbody id="roles-display">
                <template id="roles-template">
                    <tr class="repeat-item">
                        <td><strong data-repeat-text="role"></strong></td>
                        <td>
                            <span data-repeat-text="name"></span>
                            <input type="hidden" name="role">
                            <input type="hidden" name="name">
                        </td>
                        <td><a href="#" class="repeat-remove">[x]</a></td>
                    </tr>
                </template>
                <tr class="repeat-item"><td>Author</td><td>Existing Author</td></tr>
                <tr id="roles--3" class="repeat-item">
                    <td>Editor</td>
                    <td>
                        Existing Editor
                        <input type="hidden" name="edition--contributors--3--role" value="Editor">
                        <input type="hidden" name="edition--contributors--3--name" value="Existing Editor">
                    </td>
                    <td><a href="#" class="repeat-remove">[x]</a></td>
                </tr>
            </tbody>
        </table>
    </div>
`;

export const clamperSample = `
      <span class='clamp' data-before='▾  ' style='display: unset;'>
          <h6>Subjects</h6>
          <a>Ghosts</a>
          <a>Monsters</a>
          <a>Vampires</a>
          <a>Witches</a>
          <a>Challenges and Overcoming Obstacles</a>
          <a>Magic and Supernatural</a>
          <a>Cleverness</a>
          <a>School Life</a>
          <a>school stories</a>
          <a>Wizards</a>
          <a>Magic</a>
          <a>MAGIA</a>
          <a>MAGOS</a>
          <a>Juvenile fiction</a>
          <a>Fiction</a>
          <a>NOVELAS INGLESAS</a>
          <a>Schools</a>
          <a>orphans</a>
          <a>fantasy fiction</a>
          <a>England in fiction</a>
      </span>`;

export const readClassification = `
    <fieldset id="classifications">
        <div id="classification-errors" hidden></div>
        <table>
            <tbody>
                <tr id="classifications-form">
                    <td>
                        <select name="name" id="select-classification">
                            <option value="">Select one of many...</option>
                            <option value="dewey_decimal_class" data-full-label="Dewey Decimal Class">Dewey Decimal Class</option>
                            <option value="lc_classifications" data-full-label="Library of Congress Classification">Library of Congress</option>
                            <option>---</option>
                        </select>
                    </td>
                    <td><input type="text" name="value" id="classification-value"></td>
                    <td><button type="button" class="repeat-add">Add</button></td>
                </tr>
            </tbody>
            <tbody id="classifications-display">
                <template id="classifications-template">
                    <tr class="repeat-item">
                        <td><strong data-repeat-text="label"></strong></td>
                        <td>
                            <span data-repeat-text="value"></span>
                            <input type="hidden" name="name">
                            <input type="hidden" name="value">
                        </td>
                        <td><a href="#" class="repeat-remove">[x]</a></td>
                    </tr>
                </template>
                <tr id="classifications--0" class="repeat-item">
                    <td>Dewey Decimal Class</td>
                    <td>
                        530.1/1
                        <input type="hidden" name="edition--classifications--0--name" value="dewey_decimal_class">
                        <input type="hidden" name="edition--classifications--0--value" value="530.1/1">
                    </td>
                    <td><a href="#" class="repeat-remove">[x]</a></td>
                </tr>
            </tbody>
        </table>
    </fieldset>
`;

export const excerptsSample = `
    <div id="excerpts">
        <div id="excerpts-errors" hidden></div>
        <div id="excerpts-form">
            <input id="excerpts-pages" name="pages">
            <textarea id="excerpts-excerpt" name="excerpt"></textarea>
            <textarea id="excerpts-comment" name="comment"></textarea>
            <span id="excerpts-excerpt-len"></span>
            <input type="button" class="repeat-add" id="repeat-exc">
        </div>
        <h3 id="excerpts-so-far">Excerpts so far...</h3>
        <div id="excerpts-display">
            <template id="excerpts-template">
                <div class="repeat-item">
                    <input type="hidden" name="pages">
                    <input type="hidden" name="excerpt">
                    <input type="hidden" name="comment">
                    <input type="hidden" name="author--key" value="/people/editor">
                    <span data-repeat-text="excerpt"></span>
                    <span data-excerpt-page hidden></span>
                    <span data-repeat-text="comment"></span>
                    <a href="#" class="repeat-remove">[x]</a>
                </div>
            </template>
        </div>
    </div>
`;

export const linksSample = prefix => `
    <div id="link-errors" hidden></div>
    <fieldset id="links" data-prefix="${prefix}--">
        <div id="links-form">
            <input id="link-label" name="title">
            <input type="url" id="link-url" name="url">
            <button type="button" class="repeat-add">Add Link</button>
        </div>
        <ul id="links-display">
            <template id="links-template">
                <li class="repeat-item">
                    <a data-repeat-text="title"></a>
                    <span data-repeat-text="url"></span>
                    <input type="hidden" name="title">
                    <input type="hidden" name="url">
                    <a href="#" class="repeat-remove">[x]</a>
                </li>
            </template>
        </ul>
    </fieldset>
`;
