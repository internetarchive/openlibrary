<template>
    <table>
        <thead>
            <tr>
                <th class="author-index" />
                <th v-for="field in fields" :key="field">
                    {{ fieldLabel(field) }}
                </th>
            </tr>
        </thead>
        <tbody>
            <tr v-for="(role, index) in roles" :key="index">
                <td class="author-index">
                    {{ index }}
                </td>
                <td v-for="field in fields" :key="field" :class="`author-${field}`">
                    <div :title="JSON.stringify(role[field])">
                        <div v-if="field == 'type'">
                            {{ (role[field].key || role[field]).slice('/type/'.length) }}
                        </div>
                        <div v-else-if="field == 'author'">
                            <a :href="`${role[field].key}`" target="_blank">
                                {{ role[field].key.slice('/authors/'.length) }}
                            </a>
                        </div>
                        <div v-else>
                            {{ role[field] }}
                        </div>
                    </div>
                </td>
            </tr>
        </tbody>
    </table>
</template>

<script>
import { fieldLabel } from './utils.js';

export default {
    props: {
        roles: {
            type: Array,
            default: () => []
        }
    },
    computed: {
        fields() {
            return [...new Set(this.roles.flatMap(role => Object.keys(role)))].sort();
        }
    },
    methods: {
        fieldLabel
    }
};
</script>
