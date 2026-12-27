import asyncio

import httpx
from litellm.integrations.custom_logger import CustomLogger


class EconomyRouter(CustomLogger):
    async def async_filter_deployments(self, model, healthy_deployments, **kwargs):
        if model != "economy-pool":
            return healthy_deployments

        local, cloud = [], []
        for deployment in healthy_deployments:
            name = deployment["litellm_params"]["model"]
            if name.startswith("openai/qwen4-"):
                local.append(deployment)
            elif name == "minimax/MiniMax-M3.1-Flash":
                cloud.append(deployment)
        if local and await self.has_capacity():
            return local
        return cloud

    async def has_capacity(self):
        try:
            async with asyncio.timeout(0.5), httpx.AsyncClient(trust_env=False) as client:
                response = await client.get("http://qwen4-35b-strata.llm.svc.cluster.local:8080/v1/telemetry")
                state = response.raise_for_status().json()
            work = state["work"]
            # Reservations include admitted requests that have not reached an engine slot yet.
            return (
                state["instance"]["state"] == "ready"
                and work["queued"] == work["waiting"] == 0
                and 0 <= work["admission_reserved"] < work["slots_effective"]
                and work["occupied_slots"] < work["slots_effective"]
            )
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
            return False


router = EconomyRouter()
