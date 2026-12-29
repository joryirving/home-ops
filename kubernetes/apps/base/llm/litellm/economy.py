import asyncio

import httpx
from litellm.integrations.custom_logger import CustomLogger


class EconomyRouter(CustomLogger):
    # QEngine admits six sequences; beyond that it queues. Keep economy traffic
    # on the cloud lane unless the local engine has a free seat.
    LOCAL_MODEL = "openai/muse-glimmer-1-5"
    SEATS = 6
    PROMETHEUS = "http://kube-prometheus-stack-prometheus.observability.svc.cluster.local:9090/api/v1/query"
    ACTIVE_Q = 'qengine_active_sequences{service="muse-glimmer-1-5-strata"}'
    QUEUED_Q = 'qengine_queued_requests{service="muse-glimmer-1-5-strata"}'

    async def async_filter_deployments(self, model, healthy_deployments, **kwargs):
        if model != "economy-pool":
            return healthy_deployments

        local, cloud = [], []
        for deployment in healthy_deployments:
            name = deployment["litellm_params"]["model"]
            if name == self.LOCAL_MODEL:
                local.append(deployment)
            elif name == "minimax/MiniMax-M3.1-Flash":
                cloud.append(deployment)
        if local and await self.has_capacity():
            return local
        return cloud

    async def _query_value(self, client, query):
        response = await client.get(self.PROMETHEUS, params={"query": query})
        payload = response.raise_for_status().json()
        return float(payload["data"]["result"][0]["value"][1])

    async def has_capacity(self):
        try:
            async with asyncio.timeout(0.5), httpx.AsyncClient(trust_env=False) as client:
                active = await self._query_value(client, self.ACTIVE_Q)
                queued = await self._query_value(client, self.QUEUED_Q)
            return active + queued < self.SEATS
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, IndexError, TypeError):
            return False


router = EconomyRouter()
