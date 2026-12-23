package main

import (
	_ "embed"
	"html/template"
	"log"
	"net/http"
	"slices"
)

//go:embed reader.tmpl
var readerTemplate string

var readerPage = template.Must(template.New("reader").Parse(readerTemplate))

// reader mocks BookReaderAuth.php, where the site sends a patron who has a loan.
func reader(w http.ResponseWriter, r *http.Request) {
	page := struct {
		Identifier, UserID, SiteURL string
		Loan                        *loan
	}{queryParam(r, "id"), queryParam(r, "iaUserId"), publicURL, nil}
	page.Loan = activeLoan(page.Identifier, page.UserID)

	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	if page.Loan == nil {
		w.WriteHeader(403)
	}
	if err := readerPage.Execute(w, page); err != nil {
		log.Printf("writing reader page: %v", err)
	}
}

func activeLoan(identifier, userID string) *loan {
	store.mu.Lock()
	defer store.mu.Unlock()
	dropExpiredLoans()
	loans := store.active[userID]
	i := slices.IndexFunc(loans, func(l loan) bool { return l.Identifier == identifier })
	if i < 0 {
		return nil
	}
	found := loans[i]
	return &found
}
