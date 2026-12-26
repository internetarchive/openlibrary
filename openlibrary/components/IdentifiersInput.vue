<template>
    <div class="identifiers wrapper" role="table">
        <div id="identifiers-form" class="identifiers-table" role="row">
            <select v-model="selectedIdentifier" class="form-control cell1" name="name">
                <option disabled value="">{{ strings.selectOne }}</option>
                <template v-if="hasPopularIds">
                    <option v-for="entry in popularIdConfigs.filter(e => isAdmin || e.name !== 'ocaid')" :key="entry.name" :value="entry.name">
                        {{ entry.label }}
                    </option>
                    <option disabled value="">---</option>
                </template>
                <option
                    v-for="idConfig in identifierConfigsByKey"
                    :key="idConfig.name"
                    :value="idConfig.name"
                    :disabled="!isAdmin && idConfig.name === 'ocaid'"
                    :title="!isAdmin && idConfig.name === 'ocaid' ? strings.noPermission : ''"
                >
                    {{ idConfig.label }}
                </option>
            </select>
            <div class="cell2" role="cell">
                <input id="id-value" v-model.trim="inputValue" class="form-control" type="text" name="value" @keyup.enter="setIdentifier" />
            </div>
            <div class="cell3" role="cell">
                <button class="form-control" name="set" :disabled="!setButtonEnabled" @click="setIdentifier">{{ strings.set }}</button>
            </div>
        </div>

        <template v-for="(value, name) in assignedIdentifiers">
            <div v-for="(item, idx) in saveIdentifiersAsList ? value : [value]" :key="name + idx" class="assigned-identifiers-table" role="row">
                <div class="identifier-name" role="rowheader">
                    {{ identifierConfigsByKey[name]?.label ?? name }}
                </div>
                <div class="identifier-value" role="cell">
                    <a
                        v-if="identifierConfigsByKey[name]?.url"
                        :href="createIdentifierURL(identifierConfigsByKey[name]?.url, item)"
                        target="_blank"
                        rel="noopener noreferrer"
                        >{{ item }}</a
                    >
                    <span v-else>{{ item }}</span>
                </div>
                <div class="remove-button" role="cell">
                    <button
                        class="form-control"
                        :disabled="!isAdmin && name === 'ocaid'"
                        :title="!isAdmin && name === 'ocaid' ? strings.noPermission : ''"
                        @click="removeIdentifier(name, idx)"
                    >
                        {{ strings.remove }}
                    </button>
                </div>
            </div>
        </template>
    </div>
</template>

<script>
import { _, fmt } from '../plugins/openlibrary/js/i18n.js';
import { errorDisplay, setHiddenInputs, validateIdentifiers } from './IdentifiersInput/utils/utils.js';
const identifierPatterns = {
    wikidata: /^Q[1-9]\d*$/i,
    isni: /^[0]{4} ?[0-9]{4} ?[0-9]{4} ?[0-9]{3}[0-9X]$/i,
    lc_naf: /^n[bors]?[0-9]+$/,
    amazon: /^B[0-9A-Za-z]{9}$/,
    youtube: /^@[A-Za-z0-9_\-.]{3,30}/
};

export default {
    // Props are for external options; if a subelement of this is modified,
    // the view automatically re-renders
    props: {
        /** The list of ids currently associated with the entity in the database in string form */
        assignedIdsString: {
            type: String,
            required: true
        },
        /** everything from https://openlibrary.org/config/author
         * Most importantly:
         * {"identifiers": [{"label": "ISNI", "name": "isni", "notes": "", "url": "http://www.isni.org/@@@", "website": "http://www.isni.org/"}, ... ]}
         */
        idConfigString: {
            type: String,
            required: true
        },
        /** see createHiddenInputs function for usage
         * #hiddenEditionIdentifiers, #hiddenWorkIdentifiers
         */
        outputSelector: {
            type: String,
            required: true
        },
        /*
        Where to save; eg author--remote_ids-- for authors or
        edition--identifiers-- for editions
        */
        inputPrefix: {
            type: String,
            required: true
        },
        /** Editions and works can have multiple identifiers in the form of a list
         * Not applicable to author identifiers
         */
        multiple: {
            type: String,
            default: 'false'
        },
        admin: {
            type: String,
            default: 'false'
        },
        /** Maintains identifier order in the dropdown list
         * Expects a list containing the name field from the
         * respective identifiers.yaml file
         */
        popularIds: {
            type: String,
            default: ''
        }
    },

    // Data is for internal stuff. This needs to be a function so that we get
    // a fresh object every time this is initialized.
    data: () => {
        return {
            strings: {
                selectOne: _('Select one'),
                noPermission: _('You do not have permission to edit this identifier'),
                // NOTE: The button that adds the identifier typed in the box.
                set: _('Set'),
                remove: _('Remove')
            },
            selectedIdentifier: '', // Which identifier is selected in dropdown
            inputValue: '', // What user put into input
            assignedIdentifiers: {} // IDs assigned to the entity Ex: {'viaf': '12632978'} or {'abaa': ['123456','789012']}
        };
    },

    computed: {
        idConfigs: function () {
            return JSON.parse(decodeURIComponent(this.idConfigString));
        },
        popularIdConfigs: function () {
            if (this.popularIds) {
                const popularIdNames = JSON.parse(decodeURIComponent(this.popularIds));
                return this.idConfigs.filter(config => popularIdNames.includes(config.name));
            }
            return [];
        },
        identifierConfigsByKey: function () {
            return Object.fromEntries(this.idConfigs.map(e => [e.name, e]));
        },
        saveIdentifiersAsList: function () {
            return this.multiple.toLowerCase() === 'true';
        },
        setButtonEnabled: function () {
            return this.selectedIdentifier !== '' && this.inputValue !== '' && (this.isAdmin || this.selectedIdentifier !== 'ocaid');
        },
        hasPopularIds: function () {
            return Object.keys(this.popularIdConfigs).length !== 0;
        },
        isAdmin: function () {
            return this.admin.toLowerCase() === 'true';
        }
    },
    watch: {
        assignedIdentifiers: {
            handler: function () {
                this.createHiddenInputs();
            },
            deep: true
        },
        inputValue: {
            handler: function () {
                this.selectIdentifierByInputValue();
            }
        }
    },
    created: function () {
        this.assignedIdentifiers = JSON.parse(decodeURIComponent(this.assignedIdsString));
        if (this.assignedIdentifiers.length === 0) {
            this.assignedIdentifiers = {};
            return;
        }
        if (this.saveIdentifiersAsList) {
            const edition_identifiers = {};
            this.assignedIdentifiers.forEach(entry => {
                if (!edition_identifiers[entry.name]) {
                    edition_identifiers[entry.name] = [entry.value];
                } else {
                    edition_identifiers[entry.name].push(entry.value);
                }
            });
            this.assignedIdentifiers = edition_identifiers;
        }
    },

    methods: {
        setIdentifier: function () {
            // if no identifier selected don't execute
            if (!this.setButtonEnabled) return;

            if (this.selectedIdentifier === 'isni') {
                this.inputValue = this.inputValue.replace(/\s/g, '');
            }
            if (['instagram', 'bluesky', 'twitter'].includes(this.selectedIdentifier)) {
                this.inputValue = this.inputValue.replace(/^@/, '');
            }
            if (this.saveIdentifiersAsList) {
                // collect id values of matching type, or empty array if none present
                const existingIds = this.assignedIdentifiers[this.selectedIdentifier] ?? [];
                // Only one Internet Archive ID (ocaid) is allowed per edition
                if (this.selectedIdentifier === 'ocaid' && existingIds.length > 0) {
                    errorDisplay(_('Only one Internet Archive ID is allowed per edition.'), this.outputSelector);
                    return;
                }
                const validEditionId = validateIdentifiers(this.selectedIdentifier, this.inputValue, existingIds, this.outputSelector);
                if (validEditionId) {
                    if (!this.assignedIdentifiers[this.selectedIdentifier]) {
                        this.inputValue = [this.inputValue];
                    } else {
                        const updateIdentifiers = this.assignedIdentifiers[this.selectedIdentifier];
                        updateIdentifiers.push(this.inputValue);
                        this.inputValue = updateIdentifiers;
                    }
                } else {
                    return;
                }
            } else if (this.assignedIdentifiers[this.selectedIdentifier]) {
                errorDisplay(
                    fmt(_('An identifier for %(name)s already exists.'), { name: this.identifierConfigsByKey[this.selectedIdentifier].label }),
                    this.outputSelector
                );
                return;
            } else {
                errorDisplay('', this.outputSelector);
            }

            this.assignedIdentifiers[this.selectedIdentifier] = this.inputValue;
            this.inputValue = '';
            this.selectedIdentifier = '';
        },
        /** Removes an identifier with value from memory and it will be deleted from database on save */
        removeIdentifier: function (identifierName, idx = 0) {
            if (this.saveIdentifiersAsList) {
                this.assignedIdentifiers[identifierName].splice(idx, 1);
            } else {
                this.assignedIdentifiers[identifierName] = '';
            }
        },
        createHiddenInputs: function () {
            /** Right now, we have a vue component embedded as a small part of a larger form
             * There is no way for that parent form to automatically detect the inputs in a component without JS
             * This is because the vue component is in a shadow dom
             * So for now this just drops the hidden inputs into the the parent form anytime there is a change
             */
            const fields = [];
            // should save a list of ids for work + edition identifiers
            if (this.saveIdentifiersAsList) {
                let num = 0;
                for (const [key, value] of Object.entries(this.assignedIdentifiers)) {
                    for (const idx in value) {
                        fields.push([`${this.inputPrefix}--${num}--name`, key]);
                        fields.push([`${this.inputPrefix}--${num}--value`, value[idx]]);
                        num += 1;
                    }
                }
            } else {
                for (const [name, value] of Object.entries(this.assignedIdentifiers)) {
                    fields.push([`${this.inputPrefix}--${name}`, value]);
                }
            }
            setHiddenInputs(document.querySelector(this.outputSelector), fields);
        },
        selectIdentifierByInputValue: function () {
            // Ignore for edition identifiers
            if (this.saveIdentifiersAsList) {
                return;
            }
            // Selects the dropdown identifier based on the input value when possible
            for (const idtype in identifierPatterns) {
                if (this.inputValue.match(identifierPatterns[idtype])) {
                    this.selectedIdentifier = idtype;
                    break;
                }
            }
        },
        createIdentifierURL: function (identifier, urlParam) {
            return identifier.replace('@@@', urlParam.replace(/\s/g, ''));
        }
    }
};
</script>

<style>
/* This and .form-control ensure that select, input, and buttons are the same height */
select.form-control {
    height: calc(2.25rem + 2px);
}
.wrapper {
    display: inline-block;
    background-color: #f6f5ee;
    padding: 0.25rem;
}
.identifiers-table {
    display: grid;
    grid-template-columns: auto auto auto;
    gap: 4px;
}
.cell3 {
    justify-self: end;
}
.assigned-identifiers-table {
    display: grid;
    grid-template-columns: 60% auto auto;
    gap: 4px;
    align-items: center;
    margin-top: 4px;
    border-top: 1px solid #ddd;
    padding: 0.25rem 0;
}
.identifier-value,
.identifier-name {
    white-space: normal;
    overflow-wrap: break-word;
    word-break: break-word;
    min-width: 0;
}
.remove-button {
    justify-self: end;
}
/* The <select> element will cause the IdentifiersInput area to expand past its boundaries at around 850px which is why the media query targets 855px and not the standard tablet breakpoint of 768. */
@media (max-width: 855px) {
    .identifiers-table {
        grid-template-columns: 1fr auto;
        grid-template-areas:
            'cell1 cell1'
            'cell2 cell3';
    }
    .cell1 {
        grid-area: cell1;
    }
    .cell2 {
        grid-area: cell2;
    }
    .cell3 {
        grid-area: cell3;
    }
    .assigned-identifiers-table {
        grid-template-columns: minmax(0, 1fr) auto;
        grid-template-areas:
            'identifier-name remove-button'
            'identifier-value remove-button';
    }
    .identifier-name {
        grid-area: identifier-name;
        font-weight: bold;
    }
    .identifier-value {
        grid-area: identifier-value;
    }
    .remove-button {
        grid-area: remove-button;
    }
}
.form-control {
    padding: 0.375rem 0.75rem;
    font-size: 1rem;
    line-height: 1.5;
    border: 1px solid #ced4da;
}
</style>
