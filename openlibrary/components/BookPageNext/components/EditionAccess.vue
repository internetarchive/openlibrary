<script setup>
import { computed, inject, watch } from 'vue';

import { accessFor, formatNumber } from '../book.js';
import { F, S } from '../strings.js';

const props = defineProps({
    edition: { type: Object, required: true },
    large: { type: Boolean, default: false }
});

const store = inject('bookPage');
const access = computed(() => accessFor(props.edition, store.actions[props.edition.key], { demo: store.book.demo }));
const num = n => formatNumber(n, store.uiLang);
const returnTo = location.pathname + location.search;
const loginHref = `/account/login?redirect=${encodeURIComponent(returnTo)}`;
const signedIn = !!document.body.dataset.userKey;

watch(
    () => props.edition.key,
    key => store.loadActions(key),
    { immediate: true }
);

const opening = computed(() => {
    const { kind, provider, loan } = access.value;
    if (loan) {
        const until = loan.expiry && new Intl.DateTimeFormat(store.uiLang, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(loan.expiry));
        return { icon: 'book-open', label: S.readLoan, note: until ? F.loanUntil(until) : '' };
    }
    return {
        read: { icon: 'book-open', label: S.readFree, note: provider ? F.fromPartner(provider) : S.readSub },
        borrow: { icon: 'book-open', label: S.borrow, note: provider ? F.fromPartner(provider) : signedIn ? S.borrowSubSignedIn : S.borrowSub },
        listen: { icon: 'headphones', label: S.listen, note: F.fromPartner(provider) },
        preview: { icon: 'book-open', label: S.preview, note: F.previewPartner(provider) },
        special: { icon: 'book-open', label: S.special, note: S.specialSub }
    }[kind];
});

const waitlist = computed(() => access.value.waitlist);
const inLine = computed(() => {
    const { position, size } = waitlist.value;
    if (position) return position === 1 ? S.waitlistNext : F.waitlistSpot(num(position), num(size));
    return size ? F.waitlistSize(num(size)) : S.waitlistEmpty;
});

// Checked out with no waitlist to join is how the Archive lends by the hour.
const loanNote = computed(() => (access.value.kind === 'checked_out' ? S.onHourlyLoan : S.cannotWait));
const onLoan = computed(() => !!waitlist.value || access.value.kind === 'checked_out' || props.edition.avail === 'wait');
</script>

<template>
    <div v-if="opening || onLoan" class="bpn-access">
        <template v-if="opening">
            <ol-button
                variant="primary"
                :size="large ? 'large' : 'medium'"
                full-width
                :href="access.href"
                :target="access.provider ? '_blank' : null"
                :rel="access.provider ? 'noopener noreferrer' : null"
            >
                <!-- A slot of the ol-button element, which v-slot cannot target. -->
                <!-- eslint-disable-next-line vue/no-deprecated-slot-attribute -->
                <ol-icon slot="icon-start" :name="opening.icon" />
                {{ opening.label }}
            </ol-button>
            <span v-if="opening.note" class="bpn-meta bpn-access__note">{{ opening.note }}</span>
            <form v-if="access.loan" method="post" :action="access.loan.return_url">
                <input type="hidden" name="action" value="return" />
                <input type="hidden" name="redirect" :value="returnTo" />
                <ol-button type="submit" full-width>{{ S.returnBook }}</ol-button>
            </form>
        </template>

        <template v-else>
            <p class="bpn-meta">{{ loanNote }}</p>
            <template v-if="waitlist">
                <ol-button v-if="!signedIn" full-width :href="loginHref">{{ S.joinWaitlist }}</ol-button>
                <form v-else method="post" :action="waitlist.url">
                    <input type="hidden" name="action" :value="waitlist.position ? 'leave-waitinglist' : 'join-waitinglist'" />
                    <input type="hidden" name="redirect" :value="returnTo" />
                    <ol-button type="submit" full-width>{{ waitlist.position ? S.leaveWaitlist : S.joinWaitlist }}</ol-button>
                </form>
                <span class="bpn-meta bpn-access__note">{{ inLine }}</span>
            </template>
        </template>
    </div>
</template>

<style>
.bpn-access {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-md);
}

.bpn-access__note {
    text-align: center;
    text-wrap: balance;
}
</style>
