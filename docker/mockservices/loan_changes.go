package main

import (
	"encoding/json"
	"fmt"
	"log"
	"math/rand/v2"
	"net/http"
	"slices"
	"time"
)

// The feed holds the newest changesWindow events. It starts full, spread over the last
// 14 days, so a new consumer (scripts/solr_updater/loan_availability_updater.py) has a
// backlog to catch up on. Then each interval adds a batch and drops the oldest, so the
// consumer has something to poll for.
const (
	solrURL         = "http://solr:8983/solr/openlibrary/select?q=ia:*&fl=ia&rows=200&wt=json"
	changesWindow   = 1000
	changesBatch    = 50
	changesInterval = time.Minute
	loanPeriod      = 14 * 24 * time.Hour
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

// loanChanges mocks the feed read by get_loan_changes() in core/lending.py.
func loanChanges(w http.ResponseWriter, r *http.Request) {
	if !r.URL.Query().Has("action") {
		missingParam(w, "action")
		return
	}
	afterUID, err := intOr(queryParam(r, "after_uid"), 0)
	if err != nil {
		missingParam(w, "after_uid")
		return
	}
	limit, err := intOr(queryParam(r, "limit"), 1000)
	if err != nil {
		missingParam(w, "limit")
		return
	}
	if action := queryParam(r, "action"); action != "changes" {
		respond(w, 400, object{"status": "error", "error": "unsupported action: " + action})
		return
	}
	rows, latestUID := changesAfter(afterUID, limit)
	respond(w, 200, object{"status": "OK", "latest_uid": latestUID, "rows": rows})
}

func changesAfter(afterUID, limit int) (rows []loanEvent, latestUID int) {
	store.mu.Lock()
	defer store.mu.Unlock()
	if len(store.changes) > 0 {
		latestUID = store.changes[len(store.changes)-1].UID
	}
	first := slices.IndexFunc(store.changes, func(e loanEvent) bool { return e.UID > afterUID })
	if first < 0 {
		first = len(store.changes)
	}
	return page(store.changes, first, limit), latestUID
}

func seedLoanChanges() {
	identifiers := loanableIdentifiers()
	start := time.Now().UTC().Add(-loanPeriod)
	addLoanChanges(identifiers, changesWindow, func(i int) time.Time {
		return start.Add(loanPeriod / changesWindow * time.Duration(i))
	})
	log.Printf("loan changes: seeded %d events spanning the last 14 days", changesWindow)
}

func addLoanChangesForever() {
	for range time.Tick(changesInterval) {
		now := time.Now().UTC()
		addLoanChanges(loanableIdentifiers(), changesBatch, func(int) time.Time { return now })
		log.Printf("loan changes: added %d", changesBatch)
	}
}

func addLoanChanges(identifiers []string, count int, when func(i int) time.Time) {
	store.mu.Lock()
	defer store.mu.Unlock()
	for i := range count {
		eventType, extra := "return", "{}"
		if i%2 == 0 {
			eventType = "borrow"
			extra = fmt.Sprintf(`{"until": "%s"}`, when(i).Add(loanPeriod).Format(timeFormat))
		}
		uid := nextLoanUID()
		store.changes = append(store.changes, loanEvent{
			Time:       when(i).Format(timeFormat),
			Identifier: identifiers[rand.IntN(len(identifiers))],
			Username:   "@dummy",
			LoanID:     loanUUID(uid),
			EventType:  eventType,
			Extra:      extra,
			UID:        uid,
		})
	}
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
	if len(identifiers) == 0 {
		return fallbackIdentifiers
	}
	return identifiers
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
