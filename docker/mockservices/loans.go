package main

import (
	"fmt"
	"net/http"
	"slices"
	"strings"
	"sync"
	"time"
)

const timeFormat = "2006-01-02 15:04:05"

type loan struct {
	Key        string  `json:"_key"`
	ID         int     `json:"id"`
	Identifier string  `json:"identifier"`
	UserID     string  `json:"userid"`
	OLKey      *string `json:"ol_key"`
	Format     string  `json:"format"`
	ResourceID string  `json:"resource_id"`
	LoanedAt   float64 `json:"loaned_at"`
	Created    string  `json:"created"`
	Until      string  `json:"until"`
	Expiry     string  `json:"expiry"`
	Fulfilled  bool    `json:"fulfilled"`
	LoanLink   string  `json:"loan_link"`
	Book       string  `json:"book"`

	browse  bool
	expires time.Time
}

type historyRecord struct {
	Identifier string `json:"identifier"`
	UpdateDate string `json:"updatedate"`
	LoanID     string `json:"loan_id"`
}

type waitlistEntry struct {
	Identifier string `json:"identifier"`
	UserID     string `json:"userid"`
	Since      string `json:"since"`
	Status     string `json:"status"`
	Position   int    `json:"position"`
	Size       int    `json:"wl_size"`
}

// store holds all loan state, including the changes feed. Lock mu to use any of it.
var store = struct {
	mu          sync.Mutex
	lastLoanUID int
	active      map[string][]loan          // by user, oldest first
	history     map[string][]historyRecord // by user, newest first
	waiting     map[string][]waitlistEntry // by book, in queue order
	waitingFor  []string                   // the keys of waiting, oldest first
	changes     []loanEvent                // oldest first
}{
	active:  map[string][]loan{},
	history: map[string][]historyRecord{},
	waiting: map[string][]waitlistEntry{},
}

func nextLoanUID() int {
	store.lastLoanUID++
	return store.lastLoanUID
}

func loanUUID(uid int) string {
	return fmt.Sprintf("a1000001-0001-4000-8000-%012x", uid)
}

// loans mocks IA's loans API, which serves both s3_loan_api (`action`) and
// ia_lending_api (`method`) in core/lending.py, and the feed of loan changes.
func loans(w http.ResponseWriter, r *http.Request) {
	params := requestParams(r)
	// s3_loan_api() identifies the patron by their S3 keys, not a userid
	if access := textOr(params, "access", ""); access != "" && textOr(params, "userid", "") == "" {
		a, ok := accountByKeys(access, textOr(params, "secret", ""))
		if !ok {
			respond(w, 401, object{"error": "These S3 keys belong to nobody."})
			return
		}
		params["userid"] = a.itemname()
	}
	status, body := loansResponse(params)
	respond(w, status, body)
}

// loansResponse is separate from loans so that store.mu isn't held while writing to a
// client, which could be slow and block everyone else.
func loansResponse(params object) (status int, body object) {
	action, _ := text(params, "action")
	method, _ := text(params, "method")
	identifier, hasIdentifier := text(params, "identifier")
	rawUserID, hasUserID := text(params, "userid")
	userID := normalizeUserID(rawUserID)
	// The S3 waitlist requests have no userid. Any given one is kept exactly as sent.
	waitlistUserID := textOr(params, "userid", admin.itemname())

	store.mu.Lock()
	defer store.mu.Unlock()
	dropExpiredLoans()

	switch {
	case action == "changes":
		return loanChanges(params)

	case action == "availability" && identifier != "":
		a := availabilityOf(identifier)
		if a.unknown {
			return 400, object{"error": "The supplied identifier does not exist on Archive.org."}
		}
		if !hasUserID {
			return 200, object{"status": "OK", "userid": nil, "lending_status": a.groundTruth(identifier, "")}
		}
		return 200, object{"status": "OK", "userid": userID, "lending_status": a.groundTruth(identifier, userID)}

	case method == "loan.query":
		// Without a userid, the site is asking who has the book
		if !hasUserID {
			return 200, object{"result": activeLoansOf(identifier)}
		}
		result := []loan{}
		for _, l := range store.active[userID] {
			if identifier == "" || l.Identifier == identifier {
				result = append(result, l)
			}
		}
		return 200, object{"result": result}

	case method == "waitinglist.query":
		books := store.waitingFor
		if hasIdentifier {
			books = []string{identifier}
		}
		result := []waitlistEntry{}
		for _, book := range books {
			for i, entry := range store.waiting[book] {
				// Exact match: normalizing would make the account page's separate
				// @username and ol:username queries return duplicates.
				if !hasUserID || entry.UserID == rawUserID {
					ahead := bookFor(book).waiting
					entry.Position, entry.Size = ahead+i+1, ahead+len(store.waiting[book])
					result = append(result, entry)
				}
			}
		}
		return 200, object{"result": result}

	case (action == "join_waitlist" || method == "waitinglist.join") && identifier != "":
		joinWaitlist(identifier, waitlistUserID)
		return 200, object{"status": "ok"}

	case (action == "leave_waitlist" || method == "waitinglist.leave") && identifier != "":
		leaveWaitlist(identifier, waitlistUserID)
		return 200, object{"status": "ok"}

	case (action == "borrow_book" || action == "browse_book") && identifier != "":
		// "success" is archive.org's answer to a new loan; the loan is extra, for tests.
		return 200, object{"success": true, "status": "ok", "result": object{"loan": borrow(identifier, userID, action == "browse_book")}}

	case action == "return_loan" && identifier != "":
		returnLoan(identifier, userID)
		return 200, object{"status": "ok"}

	case action == "user_borrow_history":
		limit, limitErr := intOr(textOr(params, "limit", ""), 25)
		offset, offsetErr := intOr(textOr(params, "offset", ""), 0)
		if limitErr != nil || offsetErr != nil {
			limit, offset = 25, 0
		}
		return 200, object{"history": object{"items": page(store.history[userID], offset, limit)}}

	case method != "":
		return 200, object{}

	default:
		return 400, object{"error": "The requested action could not be performed.\nPlease contact info@archive.org and reference error code: invalid_action\nWe apologize for the inconvenience."}
	}
}

func normalizeUserID(userID string) string {
	if userID == "" {
		return admin.itemname()
	}
	if username, isOL := strings.CutPrefix(userID, "ol:"); isOL {
		return "@" + username
	}
	return "@" + strings.TrimPrefix(userID, "@")
}

const (
	browsePeriod = time.Hour
	borrowPeriod = 14 * 24 * time.Hour
)

// borrow always succeeds, even with no copy free: what archive.org answers then isn't known.
func borrow(identifier, userID string, browse bool) loan {
	period := borrowPeriod
	if browse {
		period = browsePeriod
	}
	now := time.Now().UTC()
	expires := now.Add(period)
	until := expires.Format(timeFormat)
	uid := nextLoanUID()
	newLoan := loan{
		Key:        fmt.Sprintf("/loans/%d", uid),
		ID:         uid,
		Identifier: identifier,
		UserID:     userID,
		Format:     "bookreader",
		ResourceID: identifier,
		LoanedAt:   float64(now.UnixMicro()) / 1e6,
		Created:    now.Format(timeFormat),
		Until:      until,
		Expiry:     until,
		Fulfilled:  true,
		LoanLink:   "/stream/" + identifier,
		Book:       "/books/ia:" + identifier,
		browse:     browse,
		expires:    expires,
	}
	active := store.active[userID]
	if i := slices.IndexFunc(active, func(l loan) bool { return l.Identifier == identifier }); i >= 0 {
		// Otherwise the feed would show two copies out
		addLoanEvent(active[i], true, now)
		active[i] = newLoan
	} else {
		store.active[userID] = append(active, newLoan)
	}
	recordHistory(identifier, userID, uid, now)
	addLoanEvent(newLoan, false, now)
	return newLoan
}

func returnLoan(identifier, userID string) {
	now := time.Now().UTC()
	for _, l := range store.active[userID] {
		if l.Identifier == identifier {
			addLoanEvent(l, true, now)
		}
	}
	store.active[userID] = slices.DeleteFunc(store.active[userID], func(l loan) bool { return l.Identifier == identifier })
	recordHistory(identifier, userID, nextLoanUID(), now)
}

// recordHistory puts a book at the top of the user's history, dropping its older record.
func recordHistory(identifier, userID string, uid int, when time.Time) {
	record := historyRecord{Identifier: identifier, UpdateDate: when.Format(timeFormat), LoanID: loanUUID(uid)}
	older := slices.DeleteFunc(store.history[userID], func(h historyRecord) bool { return h.Identifier == identifier })
	store.history[userID] = slices.Insert(older, 0, record)
}

func joinWaitlist(identifier, userID string) {
	queue := store.waiting[identifier]
	if slices.ContainsFunc(queue, func(e waitlistEntry) bool { return e.UserID == userID }) {
		return
	}
	if len(queue) == 0 {
		store.waitingFor = append(store.waitingFor, identifier)
	}
	since := time.Now().UTC().Format(timeFormat)
	store.waiting[identifier] = append(queue, waitlistEntry{Identifier: identifier, UserID: userID, Since: since, Status: "waiting"})
}

func leaveWaitlist(identifier, userID string) {
	remaining := slices.DeleteFunc(store.waiting[identifier], func(e waitlistEntry) bool { return e.UserID == userID })
	if len(remaining) > 0 {
		store.waiting[identifier] = remaining
		return
	}
	delete(store.waiting, identifier)
	store.waitingFor = slices.DeleteFunc(store.waitingFor, func(book string) bool { return book == identifier })
}

// page returns up to limit items from offset, and an empty list rather than nil past the end.
func page[T any](items []T, offset, limit int) []T {
	start := min(max(offset, 0), len(items))
	end := min(start+max(limit, 0), len(items))
	return append([]T{}, items[start:end]...)
}
