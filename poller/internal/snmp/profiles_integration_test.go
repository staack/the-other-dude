package snmp

import (
	"context"
	"os"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/staack/the-other-dude/poller/internal/testutil"
	"github.com/stretchr/testify/require"
)

func TestProfileCacheReloadKeepsSystemFallback(t *testing.T) {
	if testing.Short() {
		t.Skip("requires PostgreSQL")
	}
	url := os.Getenv("TEST_POSTGRES_URL")
	if url == "" {
		var cleanup func()
		url, cleanup = testutil.SetupPostgres(t)
		defer cleanup()
	}
	ctx := context.Background()
	config, err := pgxpool.ParseConfig(url)
	require.NoError(t, err)
	config.MaxConns = 1 // Keep the temporary table on the pool's single connection.
	pool, err := pgxpool.NewWithConfig(ctx, config)
	require.NoError(t, err)
	defer pool.Close()
	_, err = pool.Exec(ctx, `CREATE TEMP TABLE snmp_profiles (
		id text, name text, sys_object_id text, profile_data jsonb, tenant_id text, is_system boolean
	)`)
	require.NoError(t, err)
	_, err = pool.Exec(ctx, `INSERT INTO snmp_profiles VALUES
		('builtin', 'generic-snmp', NULL, '{}', NULL, true),
		('custom', 'generic-snmp', '1.2.3', '{}', 'tenant-a', false)`)
	require.NoError(t, err)
	cache := NewProfileCache(pool, time.Minute)
	for i := 0; i < 2; i++ {
		require.NoError(t, cache.Load(ctx))
		require.Equal(t, "builtin", cache.GetGenericID())
		require.Equal(t, "builtin", cache.MatchSysObjectID("1.2.3.4"))
		require.NotNil(t, cache.Get("tenant-a", "custom"))
		require.Nil(t, cache.Get("tenant-b", "custom"))
	}
}
