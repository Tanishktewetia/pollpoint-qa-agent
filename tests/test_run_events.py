from unittest.mock import AsyncMock

import pytest

from app.api.routes import runs


@pytest.mark.asyncio
async def test_run_events_streams_invalidation_only_and_closes_channel(monkeypatch):
    channel = object()
    client = type("FakeClient", (), {"remove_channel": AsyncMock()})()

    async def subscribe(on_change):
        on_change()
        return client, channel

    monkeypatch.setattr(runs.db, "subscribe_run_events", subscribe)
    response = await runs.run_events()
    assert response.media_type == "text/event-stream"
    stream = response.body_iterator
    first = await anext(stream)
    second = await anext(stream)
    await stream.aclose()
    assert "connected" in first
    assert "event: change\ndata: {}" in second
    client.remove_channel.assert_awaited_once_with(channel)
