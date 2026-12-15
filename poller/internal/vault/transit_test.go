package vault

import (
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/stretchr/testify/require"

	"github.com/staack/the-other-dude/poller/internal/config"
)

type transitTransport func(*http.Request) (*http.Response, error)

func (f transitTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	return f(req)
}

func TestTransitReadsRotatingTokenFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "token")
	cfg := &config.Config{OpenBaoTokenFile: path, OpenBaoToken: "ignored"}
	client := NewTransitClient("http://openbao:8200", cfg.ReadOpenBaoToken)
	var tokens []string
	client.httpClient.Transport = transitTransport(func(req *http.Request) (*http.Response, error) {
		defer req.Body.Close()
		tokens = append(tokens, req.Header.Get("X-Vault-Token"))
		return &http.Response{
			StatusCode: http.StatusOK,
			Body:       io.NopCloser(strings.NewReader(`{"data":{"ciphertext":"encrypted","plaintext":"YQ=="}}`)),
		}, nil
	})

	require.NoError(t, os.WriteFile(path, []byte("first\n"), 0600))
	ciphertext, err := client.Encrypt("tenant", []byte("a"))
	require.NoError(t, err)
	require.Equal(t, "encrypted", ciphertext)
	require.NoError(t, os.WriteFile(path+".new", []byte("second\n"), 0600))
	require.NoError(t, os.Rename(path+".new", path))
	clear, err := client.Decrypt("tenant", ciphertext)
	require.NoError(t, err)
	require.Equal(t, []byte("a"), clear)

	// Neither an empty file nor a missing one should send a request.
	require.NoError(t, os.WriteFile(path, nil, 0600))
	_, err = client.Decrypt("tenant", ciphertext)
	require.ErrorContains(t, err, "OPENBAO_TOKEN_FILE")
	require.NoError(t, os.Remove(path))
	_, err = client.Encrypt("tenant", []byte("a"))
	require.ErrorContains(t, err, "OPENBAO_TOKEN_FILE")
	require.Equal(t, []string{"first", "second"}, tokens)

	require.NoError(t, os.WriteFile(path, []byte("third"), 0600))
	_, err = client.Encrypt("tenant", []byte("a"))
	require.NoError(t, err)
	require.Equal(t, []string{"first", "second", "third"}, tokens)
}
