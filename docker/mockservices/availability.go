package main

import (
	"crypto/md5"
	"fmt"
	"maps"
	"math/big"
	"net/http"
	"strings"
)

// Each identifier always gets the same variant, picked by its hash.
var availabilityVariants = []object{
	// 0. "Read" (Open Access / Public Domain)
	{
		"status":         "open",
		"is_readable":    true,
		"is_lendable":    false,
		"is_previewable": true,
	},
	// 1. "Browse" (CDL available to browse *and* borrow; OL favors browse)
	{
		"status":              "borrow_available",
		"is_readable":         false,
		"is_lendable":         true,
		"available_to_borrow": true,
		"available_to_browse": true,
		"is_previewable":      true,
	},
	// 2. "Borrow" (14-day CDL borrow only; this title is not offered for browse).
	//    Needed as its own variant because user_can_borrow_edition_async() checks
	//    available_to_browse first, so a title with both flags always renders the
	//    browse CTA and the borrow CTA would otherwise be unreachable in dev.
	{
		"status":              "borrow_available",
		"is_readable":         false,
		"is_lendable":         true,
		"available_to_borrow": true,
		"available_to_browse": false,
		"is_previewable":      true,
	},
	// 3. "Join Waitlist" (All copies on loan, waitlist open)
	{
		"status":                "borrow_unavailable",
		"is_readable":           false,
		"is_lendable":           true,
		"available_to_borrow":   false,
		"available_to_browse":   false,
		"available_to_waitlist": true,
		"num_waitlist":          3,
		"is_previewable":        true,
	},
	// 4. "Checked Out" (All copies on loan, waitlist closed)
	{
		"status":                "borrow_unavailable",
		"is_readable":           false,
		"is_lendable":           true,
		"available_to_borrow":   false,
		"available_to_browse":   false,
		"available_to_waitlist": false,
		"is_previewable":        true,
	},
	// 5. "Preview Only" (Previewable on BookReader)
	{
		"status":         "preview_only",
		"is_readable":    false,
		"is_lendable":    false,
		"is_previewable": true,
	},
	// 6. "Print Disabled" / DAISY (Restricted to print-disabled patrons)
	{
		"status":           "printdisabled",
		"is_readable":      false,
		"is_lendable":      false,
		"is_printdisabled": true,
		"is_previewable":   false,
	},
	// 7. "Locate" (No digital copies on IA)
	{
		"status":         "error",
		"is_readable":    false,
		"is_lendable":    false,
		"is_previewable": false,
	},
}

func availabilityOf(identifier string) object {
	hash := md5.Sum([]byte(identifier))
	index := new(big.Int).SetBytes(hash[:])
	index.Mod(index, big.NewInt(int64(len(availabilityVariants))))
	result := maps.Clone(availabilityVariants[index.Int64()])
	result["identifier"] = identifier
	return result
}

// availability mocks IA's availability API v2. Identifiers come from the query
// string, or failing that a JSON body, as a list or separated by commas.
func availability(w http.ResponseWriter, r *http.Request) {
	params := object{}
	for key := range r.URL.Query() {
		params[key] = queryParam(r, key)
	}
	identifiers := requestedIdentifiers(params)
	if len(identifiers) == 0 && r.Method == http.MethodPost {
		identifiers = requestedIdentifiers(jsonBody(r))
	}

	responses := object{}
	for _, identifier := range identifiers {
		if identifier = strings.TrimSpace(identifier); identifier != "" {
			responses[identifier] = availabilityOf(identifier)
		}
	}
	respond(w, 200, object{"success": true, "responses": responses})
}

func requestedIdentifiers(params object) []string {
	for _, key := range []string{"identifier", "openlibrary_work", "openlibrary_edition"} {
		if list, isList := params[key].([]any); isList && len(list) > 0 {
			identifiers := []string{}
			for _, item := range list {
				identifiers = append(identifiers, fmt.Sprint(item))
			}
			return identifiers
		} else if value, _ := text(params, key); !isList && value != "" {
			return strings.Split(value, ",")
		}
	}
	return nil
}

func borrowStatus(w http.ResponseWriter, r *http.Request) {
	respond(w, 200, object{"status": "borrow_available", "identifier": r.PathValue("identifier")})
}
