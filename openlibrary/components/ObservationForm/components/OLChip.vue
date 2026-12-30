<template>
    <span class="chip" :class="[{ 'chip--selectable': selectable, 'chip--selected': isSelected }, classList]" @[canSelect]="onClick">
        <slot name="before" />
        {{ label || text }}
        <slot name="after" />
    </span>
</template>

<script>
/**
 * Displays text within a pill-shaped outline.
 */
export default {
    name: 'OLChip',
    props: {
        /**
         * The chip's value, sent with `update-selected`, and its text when it has no `label`.
         */
        text: {
            type: String,
            required: true
        },
        /**
         * Text displayed instead of `text`, such as its translation.
         */
        label: {
            type: String,
            required: false,
            default: ''
        },
        /**
         * Determines whether the chip can be selected.
         * A selected chip changes color and emits an
         * `update-selected` event.
         */
        selectable: {
            type: Boolean,
            required: false,
            default: false
        },
        /**
         * Determines whether this chip is initially selected.
         */
        selected: {
            type: Boolean,
            required: false,
            default: false
        },
        /**
         * A list of space-seperated classes that will be assigned to the chip.
         */
        classList: {
            type: String,
            required: false,
            default: ''
        }
    },
    emits: ['update-selected'],
    data: function () {
        return {
            /**
             * Tracks whether this chip is currently selected.
             *
             * @type {boolean}
             */
            isSelected: this.selected
        };
    },
    computed: {
        /**
         * Used to determine whether this chip has a click listener.
         *
         * @returns 'click' if this chip can be selected, otherwise `null`
         */
        canSelect: function () {
            return this.selectable ? 'click' : null;
        }
    },
    watch: {
        selected(newValue) {
            this.isSelected = newValue;
        }
    },
    methods: {
        /**
         * Toggles the value of `isSelected` and fires an `update-selected` event.
         */
        onClick: function () {
            this.toggleSelected();
            /**
             * Update selected event.
             *
             * @property {boolean} isSelected Selected status of this chip.
             * @property {String} text The chip's value.
             */
            this.$emit('update-selected', this.isSelected, this.text);
        },
        /**
         * Toggles the state of `isSelected`
         */
        toggleSelected: function () {
            this.isSelected = !this.isSelected;
        }
    }
};
</script>

<style scoped>
.chip {
    padding: 4px 12px;
    border: 1px solid #999999;
    border-radius: 16px;
    user-select: none;
}

.chip--selectable {
    cursor: pointer;
}

.chip--selectable:hover {
    background-color: #e6e6e6;
}

.chip--selected {
    background-color: white;
    border-color: #1976d2;
    color: #1976d2;
    background-color: #f6fafe;
}

.chip--selected:hover {
    background-color: white;
}
</style>
