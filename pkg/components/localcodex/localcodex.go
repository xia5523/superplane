package localcodex

import (
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"strings"
	"time"

	"github.com/mitchellh/mapstructure"
	"github.com/superplanehq/superplane/pkg/components/noop"
	"github.com/superplanehq/superplane/pkg/config"
	"github.com/superplanehq/superplane/pkg/configuration"
	"github.com/superplanehq/superplane/pkg/core"
	"github.com/superplanehq/superplane/pkg/registry"
)

const (
	componentName = "localCodex"
	pollHookName  = "pollLocalCodex"
	pollInterval  = 2 * time.Second
)

func init() {
	if socketPath() != "" {
		registry.RegisterAction(componentName, &action{})
	}
}

type action struct {
	noop.NoOp
}

type promptConfiguration struct {
	Prompt      string
	ReadOnly    bool
	SourceFiles string
}

type request struct {
	Operation   string `json:"operation"`
	ExecutionID string `json:"executionId"`
	Prompt      string `json:"prompt,omitempty"`
	ReadOnly    bool   `json:"readOnly,omitempty"`
	SourceFiles string `json:"sourceFiles,omitempty"`
}

type response struct {
	Pending bool   `json:"pending"`
	Output  string `json:"output"`
	Error   string `json:"error"`
}

func socketPath() string {
	if !config.LocalWorkspaceEnabled() {
		return ""
	}

	return os.Getenv("SUPERPLANE_LOCAL_CODEX_SOCKET")
}

func (c *action) Name() string        { return componentName }
func (c *action) Label() string       { return "Run Local Codex" }
func (c *action) Description() string { return "Run Codex in a Git checkout on the host." }
func (c *action) Icon() string        { return "terminal" }
func (c *action) Documentation() string {
	return "Run the host Codex CLI through the development instance's Unix socket. Enter a prompt for the Git checkout configured by the host operator."
}

func (c *action) ExampleOutput() map[string]any {
	return map[string]any{"data": map[string]any{"output": "Codex result"}}
}

func (c *action) Configuration() []configuration.Field {
	return []configuration.Field{
		{Name: "prompt", Label: "Prompt", Type: configuration.FieldTypeText, Required: true},
		{Name: "readOnly", Label: "Read-only", Type: configuration.FieldTypeBool, Description: "Analyze selected source files without shell tools."},
		{
			Name:        "sourceFiles",
			Label:       "Source files",
			Type:        configuration.FieldTypeText,
			Description: "Enter one repository-relative path per line. SuperPlane reads these files from the current Git commit.",
			VisibilityConditions: []configuration.VisibilityCondition{
				{Field: "readOnly", Values: []string{"true"}},
			},
		},
	}
}

func (c *action) Execute(ctx core.ExecutionContext) error {
	var input promptConfiguration
	if err := mapstructure.Decode(ctx.Configuration, &input); err != nil {
		return err
	}
	if strings.TrimSpace(input.Prompt) == "" {
		return fmt.Errorf("prompt is required")
	}

	executionID := ctx.ID.String()
	if _, err := bridgeCall(request{
		Operation: "start", ExecutionID: executionID, Prompt: input.Prompt,
		ReadOnly: input.ReadOnly, SourceFiles: input.SourceFiles,
	}); err != nil {
		return err
	}
	return schedulePoll(ctx.Requests, executionID)
}

func (c *action) Hooks() []core.Hook {
	return []core.Hook{{Name: pollHookName, Type: core.HookTypeInternal}}
}

func (c *action) HandleHook(ctx core.ActionHookContext) error {
	if ctx.ExecutionState.IsFinished() || ctx.ExecutionState.IsCancelling() {
		return nil
	}
	executionID, _ := ctx.Parameters["executionId"].(string)
	result, err := bridgeCall(request{Operation: "status", ExecutionID: executionID})
	if err != nil {
		return ctx.ExecutionState.Fail("error", err.Error())
	}
	if result.Pending {
		return schedulePoll(ctx.Requests, executionID)
	}
	return ctx.ExecutionState.Emit(core.DefaultOutputChannel.Name, "localCodex.finished", []any{
		map[string]any{"output": result.Output},
	})
}

func (c *action) Cancel(ctx core.ExecutionContext) error {
	_, err := bridgeCall(request{Operation: "cancel", ExecutionID: ctx.ID.String()})
	if err != nil {
		return err
	}
	return ctx.ExecutionState.Cancel()
}

func schedulePoll(requests core.RequestContext, executionID string) error {
	return requests.ScheduleActionCall(pollHookName, map[string]any{"executionId": executionID}, pollInterval)
}

func bridgeCall(input request) (response, error) {
	path := socketPath()
	if path == "" {
		return response{}, fmt.Errorf("local Codex is disabled")
	}
	conn, err := net.DialTimeout("unix", path, 3*time.Second)
	if err != nil {
		return response{}, fmt.Errorf("connect to local Codex: %w", err)
	}
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(5 * time.Second)); err != nil {
		return response{}, err
	}

	if err := json.NewEncoder(conn).Encode(input); err != nil {
		return response{}, fmt.Errorf("send local Codex prompt: %w", err)
	}

	var result response
	if err := json.NewDecoder(io.LimitReader(conn, 256*1024)).Decode(&result); err != nil {
		return response{}, fmt.Errorf("read local Codex result: %w", err)
	}
	if result.Error != "" {
		return response{}, fmt.Errorf("local Codex: %s", result.Error)
	}

	return result, nil
}
