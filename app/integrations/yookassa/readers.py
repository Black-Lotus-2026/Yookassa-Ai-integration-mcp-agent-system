from contextlib import asynccontextmanager

from app.integrations.yookassa.contracts import SourceError
from app.integrations.yookassa.demo import DemoReader
from app.integrations.yookassa.mcp import MCPReader


class Readers:
    def __init__(self, sessions, settings):
        self.sessions = sessions
        self.settings = settings

    @asynccontextmanager
    async def __call__(self, scope):
        if scope.source != self.settings.app_mode:
            raise SourceError
        if scope.source == "demo":
            yield DemoReader(self.sessions, scope)
            return
        async with MCPReader.connect(self.settings.yookassa_mcp_token.get_secret_value()) as reader:
            yield reader
