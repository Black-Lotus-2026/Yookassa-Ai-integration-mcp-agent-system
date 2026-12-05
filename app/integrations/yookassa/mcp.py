import json
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
from anyio import fail_after
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.core.schemas import minor_units
from app.integrations.yookassa.contracts import (
    PaymentSnapshot,
    RefundPage,
    RefundSnapshot,
    SourceDenied,
    SourceError,
)

MCP_URL = "https://mcp.yookassa.ru"
REFUND_LIST_TOOLS = ("get_refunds", "get_refunds_list")
READ_TOOLS = {"get_payment", "get_refund", *REFUND_LIST_TOOLS}


def normalize(data, model):
    if data.get("test") is False:
        raise ValueError("Unexpected live operation.")
    amount = data["amount"]
    value = amount["value"]
    if not isinstance(value, str) or "," in value:
        raise ValueError("Invalid provider amount.")
    fields = dict(
        external_id=data["id"],
        amount_minor=minor_units(value),
        currency=amount["currency"],
        status=data["status"],
        created_at=data.get("created_at"),
    )
    if model is RefundSnapshot:
        fields["payment_external_id"] = data["payment_id"]
        details = data.get("cancellation_details")
        fields["reason"] = details.get("reason") if isinstance(details, dict) else None
    return model.model_validate(fields)


class MCPReader:
    def __init__(self, session, schemas):
        self.session = session
        self.schemas = schemas

    @classmethod
    @asynccontextmanager
    async def connect(cls, token, *, transport=None):
        try:
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {token}"},
                timeout=8,
                transport=transport,
            ) as http_client:
                with fail_after(45):
                    async with streamable_http_client(MCP_URL, http_client=http_client) as streams:
                        async with ClientSession(*streams[:2], read_timeout_seconds=timedelta(seconds=8)) as session:
                            await session.initialize()
                            schemas = {}
                            cursor = None
                            for _ in range(20):
                                tools = await session.list_tools(cursor=cursor)
                                schemas.update(
                                    {tool.name: tool.inputSchema for tool in tools.tools if tool.name in READ_TOOLS}
                                )
                                cursor = tools.nextCursor
                                if cursor is None:
                                    break
                            if not {"get_payment", "get_refund"} <= schemas.keys() or not any(
                                name in schemas for name in REFUND_LIST_TOOLS
                            ):
                                raise SourceError
                            yield cls(session, schemas)
        except Exception as error:
            raise SourceError from error

    async def call(self, name, arguments, parse):
        if name not in READ_TOOLS:
            raise SourceError
        try:
            Draft202012Validator(self.schemas[name]).validate(arguments)
            result = await self.session.call_tool(name, arguments)
            if result.isError:
                details = result.structuredContent or {}
                if details.get("code") == "forbidden" or any(
                    item.type == "text" and item.text.strip().lower() == "forbidden" for item in result.content
                ):
                    raise SourceDenied
                raise SourceError
            if result.structuredContent is not None:
                return parse(result.structuredContent)
            if len(result.content) == 1 and result.content[0].type == "text":
                return parse(json.loads(result.content[0].text))
        except SourceError:
            raise
        except Exception as error:
            raise SourceError from error
        raise SourceError

    async def get_payment(self, external_id):
        snapshot = await self.call("get_payment", {"id": external_id}, lambda data: normalize(data, PaymentSnapshot))
        if snapshot.external_id != external_id:
            raise SourceError
        return snapshot

    async def get_refund(self, external_id):
        snapshot = await self.call("get_refund", {"id": external_id}, lambda data: normalize(data, RefundSnapshot))
        if snapshot.external_id != external_id:
            raise SourceError
        return snapshot

    async def list_refunds(self, payment_id, cursor):
        arguments = {"payment_id": payment_id, "limit": 100}
        if cursor is not None:
            arguments["next_cursor"] = cursor

        def parse(data):
            if not isinstance(data["items"], list):
                raise ValueError("Invalid refunds list.")
            return RefundPage(
                items=[normalize(item, RefundSnapshot) for item in data["items"]],
                next_cursor=data.get("next_cursor"),
            )

        name = next(name for name in REFUND_LIST_TOOLS if name in self.schemas)
        return await self.call(name, arguments, parse)
