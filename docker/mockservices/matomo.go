package main

import (
	"fmt"
	"net/http"
	"time"
)

const (
	matomoVisits = 12
	// Seconds between consecutive visits
	matomoInterval = 60
)

var matomoCohorts = []string{"visitor", "d0", "d1+", "d7+", "d14+", "d30+", "d90+"}

// Deliberately a different length from matomoCohorts (7) so cohorts and events
// don't advance in lockstep, which would leave most pairs out of the feed.
var matomoEvents = [][2]string{
	{"CTAClick", "Read"},
	{"CTAClick", "Borrow"},
	{"ReadingLog", "WantToRead"},
	{"MainNav", "MyBooks"},
	// Real traffic a consumer's schema may have no row for; included so callers
	// can assert unmapped events are ignored rather than fatal.
	{"SearchModal", "Open"},
}

// Fixed at startup and not derived from the caller's `minTimestamp`, or every visit
// would pass that filter and it couldn't be tested. Two days back is inside a client's
// maximum window, but old enough that "since a minute ago" returns nothing.
var matomoEpoch = time.Now().Add(-48 * time.Hour).Unix()

// matomo mocks Live.getLastVisitsDetails of Matomo's Reporting API, since
// matomo.archive.org can only be reached from IA's network. To use it, set
// MATOMO_URL=http://mockservices:8090/matomo
//
// `dimension1` is a flat field on the visit, as in the real response, which has no
// `customDimensions`. Errors have status 200, also like the real API.
func matomo(w http.ResponseWriter, r *http.Request) {
	form := formBody(r)
	if form["token_auth"] == "" {
		matomoError(w, "Requests to the API must be authenticated")
		return
	}
	if form["method"] != "Live.getLastVisitsDetails" {
		matomoError(w, "Mock does not implement "+form["method"])
		return
	}
	limit, limitErr := intOr(form["filter_limit"], 500)
	offset, offsetErr := intOr(form["filter_offset"], 0)
	since, sinceErr := intOr(form["minTimestamp"], 0)
	if limitErr != nil || offsetErr != nil || sinceErr != nil {
		matomoError(w, "Invalid request parameters")
		return
	}
	if limit < 1 || offset < 0 {
		matomoError(w, "filter_limit must be >= 1 and filter_offset >= 0")
		return
	}

	// Newest first, like the real endpoint
	visits := []object{}
	for i := matomoVisits - 1; i >= 0; i-- {
		if timestamp := matomoEpoch + int64(i)*matomoInterval; timestamp >= int64(since) {
			visits = append(visits, matomoVisit(i, timestamp))
		}
	}
	respond(w, 200, page(visits, offset, limit))
}

func matomoVisit(index int, timestamp int64) object {
	event := matomoEvents[index%len(matomoEvents)]
	return object{
		"idVisit":              fmt.Sprint(index),
		"dimension1":           matomoCohorts[index%len(matomoCohorts)],
		"visitorId":            fmt.Sprintf("visitor%04d", index),
		"userId":               nil,
		"firstActionTimestamp": timestamp,
		"serverTimestamp":      timestamp,
		"actionDetails": []object{
			{"type": "event", "eventCategory": event[0], "eventAction": event[1]},
			{"type": "action", "url": fmt.Sprintf("https://openlibrary.org/works/OL%dW/Mock_Book", index)},
		},
	}
}

func matomoError(w http.ResponseWriter, message string) {
	respond(w, 200, object{"result": "error", "message": message})
}
