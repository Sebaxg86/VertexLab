"""Multi-simulator telemetry adapters and source arbitration for VertexLab."""
from sims.schema import SIM_FH6, SIM_IRACING, KNOWN_SIMS
from sims.fh6 import FH6Adapter, FH6UdpSource

_ADAPTER_REGISTRY = {
    SIM_FH6: FH6Adapter,
}


def register_adapter(sim_id, adapter_cls):
    _ADAPTER_REGISTRY[sim_id] = adapter_cls


def get_adapter(sim_id=None, **kwargs):
    key = sim_id or SIM_FH6
    cls = _ADAPTER_REGISTRY.get(key)
    if cls is None and key == SIM_IRACING:
        from sims.iracing import IracingAdapter
        cls = IracingAdapter
        _ADAPTER_REGISTRY[SIM_IRACING] = cls
    if cls is None:
        raise ValueError(f'Simulador no soportado: {key}')
    return cls(**kwargs)


class SourceManager:
    """Coordinates multiple passive TelemetrySource instances with clean sim arbitration."""

    def __init__(self, mode='auto'):
        self.mode = mode if mode in ('auto', SIM_FH6, SIM_IRACING) else 'auto'
        self._sources = {}

    def register(self, source):
        self._sources[source.sim_id] = source
        return source

    def get(self, sim_id):
        return self._sources.get(sim_id)

    def accepts(self, sim_id, active_recording_sim=None):
        if self.mode != 'auto' and sim_id != self.mode:
            return False
        if active_recording_sim and sim_id != active_recording_sim:
            return False
        return True

    def start_enabled(self):
        for sim_id, source in self._sources.items():
            if self.mode in ('auto', sim_id):
                source.start()

    def stop_all(self):
        for source in self._sources.values():
            source.stop()

    def status(self):
        return {sim_id: source.status() for sim_id, source in self._sources.items()}


__all__ = [
    'SIM_FH6',
    'SIM_IRACING',
    'KNOWN_SIMS',
    'FH6Adapter',
    'FH6UdpSource',
    'SourceManager',
    'register_adapter',
    'get_adapter',
]
