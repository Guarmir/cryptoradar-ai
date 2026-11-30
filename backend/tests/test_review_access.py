from unittest.mock import Mock
import pytest
from app.billing.subscription_installation_access import InstallationGrantReader, review_uid

@pytest.mark.parametrize('enabled,uid,token,expected', [('true','review',None,True),('false','review',None,False),('true','other',None,False),('true','review','purchase',False),('true','review','',False)])
def test_review_query_is_scoped(monkeypatch,enabled,uid,token,expected):
    monkeypatch.setenv('CRYPTORADAR_REVIEW_ACCESS_ENABLED',enabled)
    monkeypatch.setenv('CRYPTORADAR_REVIEW_UID','review')
    conn=Mock()
    conn.cursor.return_value.fetchone.return_value=(False,)
    reader=InstallationGrantReader(database_url='db',push_scope='push',subscription_scope='billing',package_name='pkg',connection_factory=lambda _:conn)
    assert reader.has_access(installation_id='device',uid=uid,purchase_token=token) is False
    query,params=conn.cursor.return_value.execute.call_args.args
    assert ('OR EXISTS' in query) is expected
    assert query.count('%s') == len(params)
    if expected:
        assert params[-3:]==('push','device','review')
        assert 'AND d.enabled' in query
    if token is not None:
        assert 'g.purchase_token_hash = %s' in query

def test_missing_uid_denied(monkeypatch):
    monkeypatch.setenv('CRYPTORADAR_REVIEW_ACCESS_ENABLED','true')
    monkeypatch.delenv('CRYPTORADAR_REVIEW_UID',raising=False)
    assert review_uid() is None
