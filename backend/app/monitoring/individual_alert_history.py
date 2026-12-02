"""Account-scoped history queries. Never accept an owner UID from the HTTP client."""
from contextlib import contextmanager

from fastapi import HTTPException

FIELDS = ('event_id', 'coin_id', 'symbol', 'intent', 'position_side', 'kind',
          'interpretation', 'previous_price_usd', 'observed_price_usd',
          'change_percent', 'previous_observed_at', 'observed_at', 'threshold_percent',
          'alert_interval_minutes', 'emergency_alert_enabled', 'source', 'created_at',
          'read_at', 'push_accepted_count')
COLUMNS = ', '.join(FIELDS)
OWNER = 'scope_key = %s AND firebase_auth_uid = %s'


class PostgreSQLIndividualAlertHistory:
    def __init__(self, *, database_url, scope_key, connection_factory=None):
        if not database_url or not scope_key:
            raise ValueError('Missing history configuration.')
        self.url, self.scope, self.factory = database_url, scope_key, connection_factory

    @contextmanager
    def _cursor(self):
        if self.factory is None:
            import psycopg
            connection = psycopg.connect(self.url, connect_timeout=10)
        else:
            connection = self.factory(self.url)
        with connection as conn, conn.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '10s'")
            yield cursor

    @staticmethod
    def _event(row):
        return dict(zip(FIELDS, row)) if row is not None else None

    def list_events(self, *, uid, limit, kind=None, unread_only=False, cursor_id=None):
        if type(limit) is not int or not 1 <= limit <= 100 or kind not in (None, 'regular', 'emergency'):
            raise ValueError('Invalid history filter.')
        with self._cursor() as cur:
            params = (self.scope, uid)
            where = OWNER
            if kind is not None:
                where += ' AND kind = %s'
                params += (kind,)
            if unread_only:
                where += ' AND read_at IS NULL'
            if cursor_id is not None:
                cur.execute('SELECT observed_at, event_id FROM cryptoradar_individual_alert_events WHERE '
                            + OWNER + ' AND event_id = %s', (self.scope, uid, cursor_id))
                anchor = cur.fetchone()
                if anchor is None:
                    raise HTTPException(404, 'Cursor nao encontrado.')
                where += ' AND (observed_at, event_id) < (%s, %s)'
                params += tuple(anchor)
            cur.execute(f'SELECT {COLUMNS} FROM cryptoradar_individual_alert_events WHERE {where}'
                        ' ORDER BY observed_at DESC, event_id DESC LIMIT %s', params + (limit + 1,))
            rows = cur.fetchall()
            items = [self._event(row) for row in rows[:limit]]
            cur.execute('SELECT COUNT(*) FROM cryptoradar_individual_alert_events WHERE '
                        + OWNER + ' AND read_at IS NULL', (self.scope, uid))
            unread = cur.fetchone()[0]
            return {'alerts': items, 'unread_count': unread,
                    'next_cursor': items[-1]['event_id'] if len(rows) > limit else None}

    def get_event(self, *, uid, event_id):
        with self._cursor() as cur:
            cur.execute(f'SELECT {COLUMNS} FROM cryptoradar_individual_alert_events WHERE '
                        + OWNER + ' AND event_id = %s', (self.scope, uid, event_id))
            return self._event(cur.fetchone())

    def mark_read(self, *, uid, event_id):
        with self._cursor() as cur:
            cur.execute('UPDATE cryptoradar_individual_alert_events SET read_at = COALESCE(read_at, NOW()) WHERE '
                        + OWNER + f' AND event_id = %s RETURNING {COLUMNS}', (self.scope, uid, event_id))
            return self._event(cur.fetchone())
