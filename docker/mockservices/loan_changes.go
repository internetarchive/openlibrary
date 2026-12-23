package main

import (
	"crypto/sha1"
	"encoding/json"
	"fmt"
	"log"
	"math/rand/v2"
	"net/http"
	"slices"
	"time"
)

// The feed is a log of loans made and returned. It holds the newest changesWindow events:
// first some made-up ones spread over the last 14 days, so a new reader has a backlog to
// catch up on, then a batch more each interval, and the site's own loans as they happen.
//
// The made-up patrons return every book they take and only take books that have a copy
// free, so the feed never contradicts the availability of a book.
const (
	solrURL         = "http://solr:8983/solr/openlibrary/select?q=ia:*&fl=ia&rows=200&wt=json"
	changesWindow   = 1000
	changesBatch    = 50
	changesInterval = time.Minute
	changesPeriod   = 14 * 24 * time.Hour
)

var fallbackIdentifiers = []string{
	"recipesfromoldso00mead",
	"interiorcastleor00tere",
	"pioneersfrontier00macd",
	"completeworksofm10twai",
	"completeworksofm21twai",
	"completeworksofm01twaiiala",
	"completeworksofm00twai",
}

type loanEvent struct {
	Time       string `json:"time"`
	Identifier string `json:"identifier"`
	Username   string `json:"username"`
	LoanID     string `json:"loan_id"`
	EventType  string `json:"event_type"`
	Extra      string `json:"extra"`
	UID        int    `json:"uid"`
}

// loanChanges needs store.mu to be locked. Like the real feed, it treats an after_uid of 0
// as missing, and ignores a limit that isn't a number.
func loanChanges(params object) (status int, body object) {
	afterUID, err := intOr(textOr(params, "after_uid", ""), 0)
	if err != nil {
		return 400, object{"status": "ERROR", "error": "invalid input syntax for integer"}
	}
	if afterUID == 0 {
		return 400, object{"status": "ERROR", "error": "No since or after_uid supplied."}
	}
	limit, err := intOr(textOr(params, "limit", ""), changesWindow)
	if err != nil || limit < 0 {
		limit = changesWindow
	}
	first := slices.IndexFunc(store.changes, func(e loanEvent) bool { return e.UID > afterUID })
	if first < 0 {
		first = len(store.changes)
	}
	latestUID := 0
	if len(store.changes) > 0 {
		latestUID = store.changes[len(store.changes)-1].UID
	}
	return 200, object{"status": "OK", "latest_uid": latestUID, "rows": page(store.changes, first, limit)}
}

func seedLoanChanges() {
	identifiers := loanableIdentifiers()
	start := time.Now().UTC().Add(-changesPeriod)
	addMadeUpLoans(identifiers, changesWindow, func(i int) time.Time {
		return start.Add(changesPeriod / changesWindow * time.Duration(i))
	})
	log.Printf("loan changes: seeded %d events spanning the last 14 days", changesWindow)
}

func addLoanChangesForever() {
	for range time.Tick(changesInterval) {
		now := time.Now().UTC()
		addMadeUpLoans(loanableIdentifiers(), changesBatch, func(int) time.Time { return now })
		log.Printf("loan changes: added %d", changesBatch)
	}
}

// addMadeUpLoans adds count events: loans, each followed by its return.
func addMadeUpLoans(identifiers []string, count int, when func(i int) time.Time) {
	store.mu.Lock()
	defer store.mu.Unlock()
	for i := 0; i < count; i += 2 {
		identifier := identifiers[rand.IntN(len(identifiers))]
		// Nearly all real loans are for an hour
		browse := !bookFor(identifier).noBrowsing && rand.IntN(10) > 0
		period := borrowPeriod
		if browse {
			period = browsePeriod
		}
		l := loan{
			ID:         nextLoanUID(),
			Identifier: identifier,
			UserID:     "@dummy",
			Created:    when(i).Format(timeFormat),
			Until:      when(i).Add(period).Format(timeFormat),
			browse:     browse,
		}
		addLoanEvent(l, false, when(i))
		addLoanEvent(l, true, when(i+1))
	}
}

// addLoanEvent needs store.mu to be locked.
func addLoanEvent(l loan, returned bool, when time.Time) {
	eventType, loanType := "borrow", "NORMAL_LOAN"
	if l.browse {
		eventType, loanType = "browse", "SESSION_LOAN"
	}
	if returned {
		eventType = map[string]string{"borrow": "return", "browse": "return_browse"}[eventType]
	}
	extra, err := json.Marshal(object{
		"id":         fmt.Sprint(l.ID),
		"identifier": l.Identifier,
		"userid":     l.UserID,
		"listname":   "loan",
		"type":       loanType,
		"created":    l.Created,
		"updatedate": l.Created,
		"until":      l.Until,
	})
	if err != nil {
		panic(err) // the values are all strings
	}
	store.changes = append(store.changes, loanEvent{
		Time:       when.Format(timeFormat),
		Identifier: l.Identifier,
		Username:   l.UserID,
		LoanID:     fmt.Sprintf("%x", sha1.Sum(fmt.Append(nil, l.ID))),
		EventType:  eventType,
		Extra:      string(extra),
		UID:        nextLoanUID(),
	})
	if excess := len(store.changes) - changesWindow; excess > 0 {
		store.changes = slices.Delete(store.changes, 0, excess)
	}
}

// loanableIdentifiers returns `ia` identifiers from the local Solr, so events match books
// the dev site has. Solr may be down, or empty on a new dev environment.
func loanableIdentifiers() []string {
	identifiers, err := solrIdentifiers()
	if err != nil {
		log.Printf("loan changes: using fallback identifiers, could not read solr: %v", err)
	}
	if withCopies := slices.DeleteFunc(identifiers, hasNoFreeCopy); len(withCopies) > 0 {
		return withCopies
	}
	return slices.DeleteFunc(slices.Clone(fallbackIdentifiers), hasNoFreeCopy)
}

func hasNoFreeCopy(identifier string) bool {
	b := bookFor(identifier)
	return b.copies <= b.browsedOut+b.borrowedOut
}

func solrIdentifiers() ([]string, error) {
	client := http.Client{Timeout: 3 * time.Second}
	resp, err := client.Get(solrURL)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return nil, fmt.Errorf("status %s", resp.Status)
	}
	var result struct {
		Response struct {
			Docs []struct {
				IA []string `json:"ia"`
			} `json:"docs"`
		} `json:"response"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&result); err != nil {
		return nil, err
	}
	identifiers := []string{}
	for _, doc := range result.Response.Docs {
		identifiers = append(identifiers, doc.IA...)
	}
	return identifiers, nil
}
