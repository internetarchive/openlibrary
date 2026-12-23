package main

import (
	"crypto/md5"
	"fmt"
	"math/big"
	"net/http"
	"strings"
	"time"
)

// A book is what the mock knows about an identifier: how many copies it has, and how many
// of those patrons outside the mock hold. Everything about its availability follows from
// that and the loans in store, so the endpoints that report it can't disagree.
type book struct {
	unknown       bool // archive.org has no such item
	readable      bool // open to everyone, so never lent
	printDisabled bool
	copies        int // lendable copies; 0 if the book isn't lent
	noBrowsing    bool
	browsedOut    int
	borrowedOut   int
	waiting       int
}

// Each identifier always gets the same one of these, picked by its hash, so that every
// state of the read button can be seen in dev.
var books = []book{
	// 0. "Read"
	{readable: true},
	// 1. "Borrow", for an hour or for 14 days
	{printDisabled: true, copies: 2},
	// 2. "Borrow", only for 14 days. archive.org has no such books, but the site checks for
	//    browsing first, so nothing else reaches its code for 14-day loans.
	{printDisabled: true, copies: 1, noBrowsing: true},
	// 3. "Join Waitlist"
	{printDisabled: true, copies: 2, browsedOut: 1, borrowedOut: 1, waiting: 3},
	// 4. "Checked Out". Its one copy can only be browsed, so it has no waitlist.
	{printDisabled: true, copies: 1, browsedOut: 1},
	// 5. "Preview Only"
	{},
	// 6. "Print Disabled"
	{printDisabled: true},
	// 7. "Locate"
	{unknown: true},
}

func bookFor(identifier string) book {
	hash := md5.Sum([]byte(identifier))
	index := new(big.Int).SetBytes(hash[:])
	return books[index.Mod(index, big.NewInt(int64(len(books)))).Int64()]
}

func (b book) maxBrowsable() int {
	if b.noBrowsing {
		return 0
	}
	return b.copies
}

// maxBorrowable leaves a copy that can only be browsed, as archive.org does.
func (b book) maxBorrowable() int {
	if b.noBrowsing {
		return b.copies
	}
	return max(b.copies-1, 0)
}

// availability is how many copies of a book are free right now.
type availability struct {
	book
	browses, borrows int // active loans
	freeBrowsable    int
	freeBorrowable   int
	waitlist         int
}

// availabilityOf needs store.mu to be locked.
func availabilityOf(identifier string) availability {
	a := availability{book: bookFor(identifier)}
	a.browses, a.borrows = a.browsedOut, a.borrowedOut
	for _, l := range activeLoansOf(identifier) {
		if l.browse {
			a.browses++
		} else {
			a.borrows++
		}
	}
	free := max(a.copies-a.browses-a.borrows, 0)
	a.freeBrowsable = min(free, a.maxBrowsable())
	a.freeBorrowable = min(free, max(a.maxBorrowable()-a.borrows, 0))
	a.waitlist = a.waiting + len(store.waiting[identifier])
	return a
}

func (a availability) canBrowse() bool   { return a.freeBrowsable > 0 }
func (a availability) canBorrow() bool   { return a.freeBorrowable > 0 }
func (a availability) canWaitlist() bool { return a.maxBorrowable() > 0 && !a.canBorrow() }

func (a availability) status() string {
	switch {
	case a.readable:
		return "open"
	case a.copies == 0:
		return "private"
	case a.canBrowse() || a.canBorrow():
		return "borrow_available"
	default:
		return "borrow_unavailable"
	}
}

// bulk is the availability API's answer for one book.
func (a availability) bulk(identifier string) object {
	if a.unknown {
		return object{
			"status":                "error",
			"error_message":         "not found",
			"available_to_browse":   nil,
			"available_to_borrow":   nil,
			"available_to_waitlist": nil,
			"is_printdisabled":      nil,
			"is_readable":           nil,
			"is_lendable":           nil,
			"is_previewable":        false,
			"identifier":            nil,
			"isbn":                  nil,
			"oclc":                  nil,
			"openlibrary_work":      nil,
			"openlibrary_edition":   nil,
			"last_loan_date":        nil,
			"num_waitlist":          nil,
			"last_waitlist_date":    nil,
		}
	}
	return object{
		"status":                a.status(),
		"available_to_browse":   a.canBrowse(),
		"available_to_borrow":   a.canBorrow(),
		"available_to_waitlist": a.canWaitlist(),
		"is_printdisabled":      a.printDisabled,
		"is_readable":           a.readable,
		"is_lendable":           a.copies > 0,
		"is_previewable":        true,
		"identifier":            identifier,
		"isbn":                  nil,
		"oclc":                  nil,
		"openlibrary_work":      nil,
		"openlibrary_edition":   nil,
		"last_loan_date":        nil,
		// A string on archive.org too, unlike users_on_waitlist
		"num_waitlist":       fmt.Sprint(a.waitlist),
		"last_waitlist_date": nil,
	}
}

// groundTruth is the loans API's answer for one book, as seen by a patron, or by nobody if
// userID is "". It needs store.mu to be locked.
func (a availability) groundTruth(identifier, userID string) object {
	loans, onWaitlist := store.active[userID], false
	for _, entry := range store.waiting[identifier] {
		onWaitlist = onWaitlist || entry.UserID == userID
	}
	hasBrowsed, hasBorrowed := false, false
	for _, l := range loans {
		if l.Identifier == identifier {
			hasBrowsed, hasBorrowed = l.browse, !l.browse
		}
	}
	return object{
		"is_lendable":                  a.copies > 0,
		"is_printdisabled":             a.printDisabled,
		"is_readable":                  a.readable,
		"is_login_required":            false,
		"max_lendable_copies":          a.copies,
		"available_lendable_copies":    max(a.copies-a.browses-a.borrows, 0),
		"max_browsable_copies":         a.maxBrowsable(),
		"available_browsable_copies":   a.freeBrowsable,
		"max_borrowable_copies":        a.maxBorrowable(),
		"available_borrowable_copies":  a.freeBorrowable,
		"users_on_waitlist":            a.waitlist,
		"last_waitlist":                nil,
		"copies_reserved_for_waitlist": 0,
		"upgradable_browses":           0,
		"active_browses":               a.browses,
		"last_browse":                  nil,
		"next_browse_expiration":       nil,
		"active_borrows":               a.borrows,
		"last_borrow":                  nil,
		"next_borrow_expiration":       nil,
		"orphaned_acs_loans":           0,
		"available_to_browse":          a.canBrowse(),
		"available_to_borrow":          a.canBorrow(),
		"available_to_waitlist":        a.canWaitlist(),
		"user_is_printdisabled":        false,
		"user_loan_count":              len(loans),
		"user_at_max_loans":            false,
		"user_has_browsed":             hasBrowsed,
		"user_has_borrowed":            hasBorrowed,
		"user_loan_record":             []any{},
		"user_on_waitlist":             onWaitlist,
		"user_can_claim_waitlist":      false,
		"user_has_acs_borrowed":        false,
	}
}

// availabilityAPI mocks IA's availability API v2. Identifiers come from the query string,
// or failing that a JSON body, as a list or separated by commas.
//
// Asked about a work or edition, the real API finds a scan of it and gives that scan's
// identifier. This doesn't look one up: it treats the work or edition ID as the identifier.
func availabilityAPI(w http.ResponseWriter, r *http.Request) {
	params := object{}
	for key := range r.URL.Query() {
		params[key] = queryParam(r, key)
	}
	identifiers := requestedIdentifiers(params)
	if len(identifiers) == 0 && r.Method == http.MethodPost {
		identifiers = requestedIdentifiers(jsonBody(r))
	}
	if len(identifiers) == 0 {
		respond(w, 404, object{"error": "Missing identifier, isbn, oclc, openlibrary_work, or openlibrary_edition"})
		return
	}
	respond(w, 200, object{"success": true, "responses": bulkAvailability(identifiers)})
}

func bulkAvailability(identifiers []string) object {
	store.mu.Lock()
	defer store.mu.Unlock()
	responses := object{}
	for _, identifier := range identifiers {
		responses[identifier] = availabilityOf(identifier).bulk(identifier)
	}
	return responses
}

func requestedIdentifiers(params object) []string {
	for _, key := range []string{"identifier", "openlibrary_work", "openlibrary_edition"} {
		var values []string
		if list, isList := params[key].([]any); isList {
			for _, item := range list {
				values = append(values, fmt.Sprint(item))
			}
		} else {
			values = strings.Split(textOr(params, key, ""), ",")
		}
		identifiers := []string{}
		for _, value := range values {
			if value = strings.TrimSpace(value); value != "" {
				identifiers = append(identifiers, value)
			}
		}
		if len(identifiers) > 0 {
			return identifiers
		}
	}
	return nil
}

func borrowStatus(w http.ResponseWriter, r *http.Request) {
	respond(w, 200, object{"status": "borrow_available", "identifier": r.PathValue("identifier")})
}

// activeLoansOf needs store.mu to be locked.
func activeLoansOf(identifier string) []loan {
	dropExpiredLoans()
	found := []loan{}
	for _, loans := range store.active {
		for _, l := range loans {
			if l.Identifier == identifier {
				found = append(found, l)
			}
		}
	}
	return found
}

// dropExpiredLoans needs store.mu to be locked.
func dropExpiredLoans() {
	now := time.Now()
	for userID, loans := range store.active {
		kept := loans[:0]
		for _, l := range loans {
			if now.Before(l.expires) {
				kept = append(kept, l)
			} else {
				addLoanEvent(l, true, l.expires)
			}
		}
		store.active[userID] = kept
	}
}
