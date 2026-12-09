package config

import (
	"net"
	"os"
	"path/filepath"
)

// LANWorkspaceRequested disables development sign-in shortcuts for a private LAN workspace.
func LANWorkspaceRequested() bool {
	ip := net.ParseIP(os.Getenv("SUPERPLANE_DEV_WEB_BIND"))
	return os.Getenv("SUPERPLANE_LOCAL_WORKSPACE_EMAIL") != "" && ip != nil && ip.IsPrivate()
}

// LocalWorkspaceEnabled enables the development canvas and the local operator entry.
func LocalWorkspaceEnabled() bool {
	if os.Getenv("APP_ENV") != "development" ||
		os.Getenv("SUPERPLANE_LOCAL_WORKSPACE_EMAIL") == "" ||
		!filepath.IsAbs(os.Getenv("SUPERPLANE_LOCAL_CODEX_SOCKET")) {
		return false
	}
	if os.Getenv("SUPERPLANE_DEV_WEB_BIND") == "127.0.0.1" {
		return true
	}
	return LANWorkspaceRequested() && len(os.Getenv("JWT_SECRET")) >= 48 && len(os.Getenv("SESSION_SECRET")) >= 48
}
