package main

import (
	"testing"
	"time"
)

func TestExpiredLoanFreesItsCopy(t *testing.T) {
	const book, user = "expiring-book", "@reader"
	borrow(book, user, true)
	store.active[user][0].expires = time.Now().Add(-time.Second)

	if found := activeLoansOf(book); len(found) != 0 {
		t.Errorf("still on loan: %v", found)
	}
	if last := store.changes[len(store.changes)-1]; last.EventType != "return_browse" {
		t.Errorf("the feed's last event is %q", last.EventType)
	}
}
