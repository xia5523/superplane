package authentication

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"time"

	"github.com/superplanehq/superplane/pkg/config"
	"github.com/superplanehq/superplane/pkg/models"
)

func (a *Handler) localWorkspaceSession(w http.ResponseWriter, r *http.Request) {
	if !config.LocalWorkspaceEnabled() {
		http.NotFound(w, r)
		return
	}

	w.Header().Set("Cache-Control", "no-store")
	if r.Method == http.MethodGet {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
		_, _ = w.Write([]byte(localWorkspacePage))
		return
	}

	directory := filepath.Dir(os.Getenv("SUPERPLANE_LOCAL_CODEX_SOCKET"))
	if err := consumeWorkspaceLink(directory, r.Header.Get("X-SuperPlane-Local-Key")); err != nil {
		http.Error(w, "Invalid local workspace link", http.StatusUnauthorized)
		return
	}

	account, err := models.FindAccountByEmail(os.Getenv("SUPERPLANE_LOCAL_WORKSPACE_EMAIL"))
	if err != nil || account.IsBlocked() {
		http.Error(w, "Local workspace account is unavailable", http.StatusForbidden)
		return
	}

	if err := IssueAccountSession(w, r, a.jwtSigner, account.ID.String()); err != nil {
		http.Error(w, "Could not open the local workspace", http.StatusInternalServerError)
		return
	}

	w.WriteHeader(http.StatusNoContent)
}

const workspaceLinkTTL = 30 * time.Minute

func consumeWorkspaceLink(directory, token string) error {
	decoded, err := hex.DecodeString(token)
	if err != nil || len(decoded) != 32 {
		return errors.New("invalid local workspace link")
	}
	digest := sha256.Sum256(decoded)
	path := filepath.Join(directory, "workspace-link-"+hex.EncodeToString(digest[:]))
	stat, err := os.Stat(path)
	if err != nil {
		return err
	}
	now := time.Now()
	if now.Sub(stat.ModTime()) > workspaceLinkTTL || stat.ModTime().After(now) {
		return errors.New("expired local workspace link")
	}
	// Removing the entry consumes the link, including when requests race.
	return os.Remove(path)
}

const localWorkspacePage = `<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>SuperPlane local workspace</title>
<p id="status">Opening SuperPlane...</p>
<script>
const key = location.hash.slice(1);
history.replaceState(null, "", location.pathname);
const status = document.getElementById("status");
if (!key) {
  status.textContent = "Open your SuperPlane sign-in link.";
} else {
  fetch(location.pathname, {
    method: "POST",
    headers: { "X-SuperPlane-Local-Key": key }
  }).then((response) => {
    if (response.ok) {
      location.replace("/");
    } else {
      status.textContent = "Could not open the local workspace. Check the link and account.";
    }
  }).catch(() => {
    status.textContent = "Could not reach SuperPlane.";
  });
}
</script>`
