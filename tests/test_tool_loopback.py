import asyncio

import pytest

from backend.tool_rpc import ToolChannel


@pytest.mark.parametrize(
    ("family", "address"),
    [
        ("ipv4", "[::1]:25100"),
        ("ipv4", "0.0.0.0:25100"),
        ("ipv4", "localhost:25100"),
        ("ipv4", "127.0.0.2:25100"),
        ("ipv4", "127.0.0.1:25600"),
        ("ipv6", "127.0.0.1:25100"),
        ("127.0.0.1", "127.0.0.1:25100"),
        ("", "[::1]:25100"),
    ],
)
def test_cross_environment_or_other_family_is_never_silently_selected(monkeypatch, family, address):
    monkeypatch.delenv("RENT_RPC_DISCOVERY", raising=False)
    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("MS_RPC_LOOPBACK", family)
    monkeypatch.setenv("RENT_RPC_ENDPOINTS", address)
    monkeypatch.setenv("ER_TOOL_KEY", "a" * 64)
    with pytest.raises(ValueError):
        ToolChannel.from_env()


def test_ipv4_peer_proof_still_binds_the_rpc_port(monkeypatch):
    monkeypatch.delenv("RENT_RPC_DISCOVERY", raising=False)
    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("MS_RPC_LOOPBACK", "ipv4")
    monkeypatch.setenv("RENT_RPC_ENDPOINTS", "127.0.0.1:25100")
    monkeypatch.setenv("ER_TOOL_KEY", "a" * 64)

    async def run():
        channel = ToolChannel.from_env()
        try:
            assert [peer.identity for peer in channel._pool] == ["erms/dev/gateway@25100"]
        finally:
            await channel.close()

    asyncio.run(run())
