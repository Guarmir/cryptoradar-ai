"""Offline operator CLI. Default is read-only; no credentials in arguments."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

from app.account.deletion_inventory import inventory
from app.account.deletion_service import FirebaseDeletionIdentity, execute_account_deletion
from app.account.deletion_store import purge_expired_purchase_claims


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode', nargs='?', default='inspect', choices=('inspect', 'delete', 'purge'))
    p.add_argument('--host', required=True, help='Verified direct database hostname')
    p.add_argument('--database', required=True, choices=('neondb', 'cryptoradar_deletion_test'))
    p.add_argument('--uid')
    p.add_argument('--execute', action='store_true')
    p.add_argument('--identity-confirmed', action='store_true')
    p.add_argument('--maintenance-confirmed', action='store_true')
    p.add_argument('--backup-confirmed', action='store_true')
    p.add_argument('--commercial-review-confirmed', action='store_true')
    p.add_argument('--retain-until', help='ISO timestamp with timezone')
    p.add_argument('--retention-review-confirmed', action='store_true')
    return p


def validate(args, url):
    u = urlsplit(url)
    if (u.scheme not in ('postgresql', 'postgres') or u.hostname != args.host
            or u.path != '/' + args.database or not u.username or not u.password
            or u.port not in (None, 5432) or u.fragment):
        raise ValueError('Destino invalido')
    from urllib.parse import parse_qsl
    options = parse_qsl(u.query, keep_blank_values=True)
    if (len(dict(options)) != len(options) or set(dict(options)) - {'sslmode', 'channel_binding'}
            or dict(options).get('sslmode') not in ('require', 'verify-ca', 'verify-full')):
        raise ValueError('Parametros de conexao invalidos')
    if args.mode != 'purge' and (not args.uid or args.uid != args.uid.strip() or len(args.uid) > 128):
        raise ValueError('UID invalido')
    if args.mode == 'purge' and args.uid is not None:
        raise ValueError('Limpeza nao recebe UID')
    if args.mode != 'inspect':
        if not (args.execute and args.maintenance_confirmed and args.backup_confirmed):
            raise ValueError('Confirmacoes obrigatorias')
        if args.mode == 'delete' and not args.identity_confirmed:
            raise ValueError('Identidade nao confirmada')
        if args.mode == 'purge' and not args.retention_review_confirmed:
            raise ValueError('Revisao de retencao obrigatoria')
    elif args.execute:
        raise ValueError('Consulta nao aceita execute')
    if args.mode != 'delete' and (args.commercial_review_confirmed or args.retain_until):
        raise ValueError('Opcoes comerciais exclusivas da exclusao')
    if args.commercial_review_confirmed != bool(args.retain_until):
        raise ValueError('Revisao comercial e prazo devem ser informados juntos')
    deadline = datetime.fromisoformat(args.retain_until) if args.retain_until else None
    if deadline is not None and (deadline.utcoffset() is None or deadline <= datetime.now(timezone.utc)):
        raise ValueError('Prazo invalido')
    return deadline


def run(args, url, *, connect, identity_factory, prompt=input, emit=print):
    deadline = validate(args, url)
    with connect(url, autocommit=False) as conn:
        if conn.info.host != args.host or conn.info.dbname != args.database:
            raise ValueError('Destino conectado divergente')
        # Never allow an inherited search_path to select an alternate schema.
        conn.execute('SET search_path TO public, pg_catalog')
        conn.commit()
        emit('Destino: ' + args.host + '/' + args.database)
        if args.mode in ('inspect', 'delete'):
            emit(json.dumps(inventory(conn, args.uid), sort_keys=True))
        if args.mode == 'inspect':
            return
        if args.mode == 'delete':
            phrase = 'DELETE ' + args.database + ' ' + args.uid
        else:
            count = conn.execute('SELECT count(*) FROM cryptoradar_deleted_purchase_claims WHERE retain_until <= NOW()').fetchone()[0]
            conn.rollback()
            emit('Registros vencidos: ' + str(count))
            phrase = 'PURGE ' + args.database
        if prompt('Digite exatamente ' + phrase + ': ') != phrase:
            raise ValueError('Confirmacao divergente')
        if args.mode == 'delete':
            result = execute_account_deletion(conn, identity_factory(), args.uid,
                confirmation=args.uid, identity_confirmed=True,
                maintenance_confirmed=True, backup_confirmed=True,
                commercial_review_confirmed=args.commercial_review_confirmed,
                retain_until=deadline)
        else:
            result = purge_expired_purchase_claims(conn,
                confirmation='PURGE_EXPIRED_PURCHASE_CLAIMS', maintenance_confirmed=True)
        emit(json.dumps(result, sort_keys=True))
        emit('Operacao concluida')


def firebase_identity():
    import firebase_admin
    app = firebase_admin.initialize_app()
    return FirebaseDeletionIdentity(app=app, expected_project_id='cryptoradar-4a346')


def main():
    args = parser().parse_args()
    try:
        import psycopg
        run(args, os.environ['CRYPTORADAR_ACCOUNT_ADMIN_DATABASE_URL'],
            connect=psycopg.connect, identity_factory=firebase_identity)
    except (Exception, KeyboardInterrupt):
        # Do not echo exceptions: database drivers may include sensitive details.
        print('Operacao interrompida. Verifique destino, confirmacoes e estado da conta; nao repita automaticamente.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
