package authentication

import (
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/mux"
)

func TestLocalWorkspaceRequiresPrivateBindAndLoginProof(t *testing.T) {
	t.Setenv("APP_ENV", "development")
	t.Setenv("SUPERPLANE_LOCAL_WORKSPACE_EMAIL", "owner@example.com")
	t.Setenv("SUPERPLANE_LOCAL_CODEX_SOCKET", filepath.Join(t.TempDir(), "codex.sock"))
	t.Setenv("JWT_SECRET", strings.Repeat("j", 64))
	t.Setenv("SESSION_SECRET", strings.Repeat("s", 64))

	for _, tc := range []struct {
		name string
		bind string
		want int
	}{
		{name: "all interfaces", bind: "0.0.0.0", want: http.StatusNotFound},
		{name: "private LAN without a link", bind: "192.168.1.10", want: http.StatusUnauthorized},
		{name: "loopback without a link", bind: "127.0.0.1", want: http.StatusUnauthorized},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("SUPERPLANE_DEV_WEB_BIND", tc.bind)
			router := mux.NewRouter()
			handler := Handler{isDev: true}
			handler.RegisterRoutes(router)

			request := httptest.NewRequest(http.MethodPost, "/auth/local-workspace", nil)
			response := httptest.NewRecorder()
			router.ServeHTTP(response, request)

			if response.Code != tc.want || len(response.Result().Cookies()) != 0 {
				t.Fatalf("got status %d and %d cookies, want %d and no cookies", response.Code, len(response.Result().Cookies()), tc.want)
			}
		})
	}
}

func TestConsumeWorkspaceLinkExpiresAndCannotBeReused(t *testing.T) {
	directory := t.TempDir()
	createLink := func(key byte) (string, string) {
		t.Helper()
		token := make([]byte, 32)
		token[0] = key
		digest := sha256.Sum256(token)
		path := filepath.Join(directory, "workspace-link-"+hex.EncodeToString(digest[:]))
		if err := os.WriteFile(path, nil, 0600); err != nil {
			t.Fatal(err)
		}
		return hex.EncodeToString(token), path
	}

	valid, _ := createLink(1)
	if err := consumeWorkspaceLink(directory, valid); err != nil {
		t.Fatalf("consume valid link: %v", err)
	}
	if err := consumeWorkspaceLink(directory, valid); err == nil {
		t.Fatal("link worked again")
	}

	expired, path := createLink(2)
	past := time.Now().Add(-workspaceLinkTTL - time.Minute)
	if err := os.Chtimes(path, past, past); err != nil {
		t.Fatal(err)
	}
	if err := consumeWorkspaceLink(directory, expired); err == nil {
		t.Fatal("expired link worked")
	}
}
