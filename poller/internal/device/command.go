package device

import (
	"fmt"
	"time"

	routeros "github.com/go-routeros/routeros/v3"
)

// CommandRequest is the JSON payload received from the Python backend via NATS.
type CommandRequest struct {
	DeviceID string   `json:"device_id"`
	Command  string   `json:"command"`
	Args     []string `json:"args"`
}

// CommandResponse is the JSON payload returned to the Python backend via NATS.
type CommandResponse struct {
	Success bool                `json:"success"`
	Data    []map[string]string `json:"data"`
	Error   string              `json:"error,omitempty"`
}

// ExecuteCommand runs an arbitrary RouterOS API command on a connected device.
// The command string is the full path (e.g., "/ip/address/print").
// Args are optional RouterOS API arguments (e.g., "=.proplist=.id,address").
func ExecuteCommand(client *routeros.Client, command string, args []string) CommandResponse {
	cmdParts := make([]string, 0, 1+len(args))
	cmdParts = append(cmdParts, command)
	cmdParts = append(cmdParts, args...)

	// RouterOS 7.18+ answers an empty print with "!empty"; go-routeros v3.0.1
	// ignores it, so an empty result is simply a reply with no rows.
	reply, err := client.Run(cmdParts...)
	if err != nil {
		return CommandResponse{Success: false, Data: nil, Error: err.Error()}
	}

	data := make([]map[string]string, 0, len(reply.Re))
	for _, re := range reply.Re {
		data = append(data, re.Map)
	}

	return CommandResponse{Success: true, Data: data}
}

// ExecuteCommandTimeout is ExecuteCommand with a limit on how long the device
// may take to answer. On expiry the connection is closed, which ends the
// pending read; the caller's own CloseDevice remains safe.
func ExecuteCommandTimeout(client *routeros.Client, command string, args []string, timeout time.Duration) CommandResponse {
	done := make(chan CommandResponse, 1)
	go func() { done <- ExecuteCommand(client, command, args) }()
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case resp := <-done:
		return resp
	case <-timer.C:
		CloseDevice(client)
		return CommandResponse{Success: false, Error: fmt.Sprintf("device did not answer within %s", timeout)}
	}
}
