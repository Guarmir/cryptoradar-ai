"""Immutable historical evidence from the existing alert policy.

No trading recommendation, delivery, authorization or database access here.
The worker supplies a verified asset and an accepted alert decision.
"""
from dataclasses import dataclass
from datetime import datetime
from math import isclose, isfinite
from uuid import UUID, uuid4

from app.monitoring.individual_monitoring_intent import MonitoringIntent, interpret_observation


@dataclass(frozen=True)
class IndividualAlertEvent:
    event_id: UUID
    coin_id: str
    symbol: str
    intent: str
    position_side: str | None
    kind: str
    interpretation: str
    previous_price_usd: float
    observed_price_usd: float
    change_percent: float
    previous_observed_at: datetime
    observed_at: datetime
    threshold_percent: float
    alert_interval_minutes: int
    emergency_alert_enabled: bool
    source: str = 'coingecko'

    @classmethod
    def from_decision(cls, *, asset, state, interpretation, settings, decision):
        intent = MonitoringIntent(asset.intent, asset.side)
        coin_id, symbol = asset.coin_id, asset.symbol
        if (not isinstance(coin_id, str) or not 1 <= len(coin_id) <= 200
                or coin_id != coin_id.strip().lower() or '\x00' in coin_id
                or not isinstance(symbol, str) or not 1 <= len(symbol) <= 50
                or symbol != symbol.strip().upper() or '\x00' in symbol
                or state.target.coin_id != coin_id):
            raise ValueError('Identidade do ativo invalida.')
        previous, current = state.previous_observation, state.current_observation
        if previous is None or current is None:
            raise ValueError('Observacoes incompletas.')
        before, after = previous.observed_at, current.observed_at
        if (not all(isinstance(t, datetime) and t.utcoffset() is not None for t in (before, after, decision.observed_at))
                or decision.observed_at != after
                or not 0 < (after - before).total_seconds() <= 300):
            raise ValueError('Horarios de observacao invalidos.')
        p0, p1, change = previous.price, current.price, decision.change_percent
        if (not all(type(v) in (int, float) and isfinite(v) for v in (p0, p1, change))
                or p0 <= 0 or p1 <= 0 or change <= -100
                or not isclose(change, (p1-p0)/p0*100, rel_tol=1e-9, abs_tol=1e-9)):
            raise ValueError('Variacao ou preco invalido.')
        if interpretation != interpret_observation(state, intent):
            raise ValueError('Interpretacao inconsistente.')
        if (type(settings.interval_minutes) is not int or settings.interval_minutes not in (5,15,30,60)
                or type(settings.emergency_enabled) is not bool):
            raise ValueError('Configuracao invalida.')
        if decision.kind == 'emergency':
            threshold = 2.0
            if interpretation != 'adverse_movement' or not settings.emergency_enabled:
                raise ValueError('Emergencia invalida.')
        elif decision.kind == 'regular':
            threshold = 0.5
        else:
            raise ValueError('Prioridade invalida.')
        if abs(change) < threshold:
            raise ValueError('Variacao abaixo do criterio.')
        return cls(uuid4(), coin_id, symbol, intent.intent, intent.side,
                   decision.kind, interpretation, p0, p1, change, before, after,
                   threshold, settings.interval_minutes, settings.emergency_enabled)
