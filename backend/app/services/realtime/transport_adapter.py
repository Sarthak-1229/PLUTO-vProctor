"""Media transport abstraction layer supporting WebRTC P2P + STUN/TURN and SFU extensibility."""
from __future__ import annotations

import abc
import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, List, Optional
from backend.app.config import settings


def generate_ephemeral_turn_credentials(
    secret: str,
    *,
    user_id: str = "pluto",
    ttl_seconds: int = 3600,
    now_epoch: Optional[int] = None,
) -> Dict[str, Any]:
    """Generate RFC-compatible short-lived TURN REST API credentials (HMAC-SHA1)."""
    ttl = max(60, min(86400, int(ttl_seconds)))
    expires_at = int(now_epoch if now_epoch is not None else time.time()) + ttl
    safe_user = str(user_id or "pluto").replace(":", "_")[:64]
    username = f"{expires_at}:{safe_user}"
    digest = hmac.new(secret.encode("utf-8"), username.encode("utf-8"), hashlib.sha1).digest()
    credential = base64.b64encode(digest).decode("ascii")
    return {"username": username, "credential": credential, "expires_at": expires_at}


class MediaTransportAdapter(abc.ABC):
    """Abstract contract for live media session establishment and negotiation."""

    @abc.abstractmethod
    def get_transport_type(self) -> str:
        """Return the transport mode identifier ('p2p' or 'sfu')."""
        raise NotImplementedError

    @abc.abstractmethod
    def get_ice_servers(self, *, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return configured STUN and TURN server credentials for WebRTC ICE negotiation."""
        raise NotImplementedError

    @abc.abstractmethod
    def generate_join_credentials(
        self,
        *,
        room_id: str,
        user_id: str,
        user_name: str,
        role: str,
    ) -> Dict[str, Any]:
        """Generate client-side session credentials or tokens for joining media."""
        raise NotImplementedError

    @abc.abstractmethod
    def validate_signal_payload(self, signal_type: str, payload: Dict[str, Any]) -> bool:
        """Validate signaling message payload schema before relaying."""
        raise NotImplementedError


class P2PMediaTransportAdapter(MediaTransportAdapter):
    """Browser-to-browser WebRTC Peer-to-Peer media with WebSocket signaling."""

    def get_transport_type(self) -> str:
        return "p2p"

    def get_ice_servers(self, *, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        ice: List[Dict[str, Any]] = []
        for stun_url in settings.STUN_SERVERS:
            if stun_url.strip():
                ice.append({"urls": stun_url.strip()})

        shared_secret = (getattr(settings, "TURN_SHARED_SECRET", "") or "").strip()
        ephemeral = None
        if shared_secret:
            ephemeral = generate_ephemeral_turn_credentials(
                shared_secret,
                user_id=user_id or "anon",
                ttl_seconds=int(getattr(settings, "TURN_CREDENTIAL_TTL_SECONDS", 3600)),
            )

        for turn_url in settings.TURN_SERVER_URLS:
            if turn_url.strip():
                server_dict: Dict[str, Any] = {"urls": turn_url.strip()}
                if ephemeral is not None:
                    server_dict["username"] = ephemeral["username"]
                    server_dict["credential"] = ephemeral["credential"]
                else:
                    if settings.TURN_USERNAME:
                        server_dict["username"] = settings.TURN_USERNAME
                    if settings.TURN_CREDENTIAL:
                        server_dict["credential"] = settings.TURN_CREDENTIAL
                ice.append(server_dict)
        return ice

    def generate_join_credentials(
        self,
        *,
        room_id: str,
        user_id: str,
        user_name: str,
        role: str,
    ) -> Dict[str, Any]:
        return {
            "transport": "p2p",
            "room_id": room_id,
            "user_id": user_id,
            "user_name": user_name,
            "role": role,
            "ice_servers": self.get_ice_servers(user_id=user_id),
        }

    def validate_signal_payload(self, signal_type: str, payload: Dict[str, Any]) -> bool:
        if not isinstance(payload, dict) or not isinstance(signal_type, str):
            return False
        if signal_type in ("offer", "answer"):
            sdp = payload.get("sdp")
            type_field = payload.get("type")
            return bool(isinstance(sdp, str) and 0 < len(sdp) <= 32768 and type_field in ("offer", "answer"))
        elif signal_type in ("ice_candidate", "ice-candidate"):
            candidate = payload.get("candidate")
            return candidate is not None and len(str(candidate)) <= 4096
        elif signal_type in ("bye", "renegotiate", "media_state"):
            return len(json.dumps(payload)) <= 4096 if hasattr(payload, "keys") else False
        return False


class SFUMediaTransportAdapter(MediaTransportAdapter):
    """Extensible Selective Forwarding Unit (e.g. LiveKit) adapter boundary."""

    def __init__(self, sfu_url: Optional[str] = None):
        self.sfu_url = sfu_url or settings.SFU_URL

    def get_transport_type(self) -> str:
        return "sfu"

    def get_ice_servers(self, *, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        return []  # SFU coordinates ICE directly

    def generate_join_credentials(
        self,
        *,
        room_id: str,
        user_id: str,
        user_name: str,
        role: str,
    ) -> Dict[str, Any]:
        return {
            "transport": "sfu",
            "sfu_url": self.sfu_url,
            "room_id": room_id,
            "user_id": user_id,
            "user_name": user_name,
            "role": role,
            "token": f"sfu_token_{room_id}_{user_id}",
        }

    def validate_signal_payload(self, signal_type: str, payload: Dict[str, Any]) -> bool:
        if not isinstance(payload, dict) or not isinstance(signal_type, str):
            return False
        return signal_type in ("offer", "answer", "ice_candidate", "ice-candidate", "bye", "renegotiate", "media_state")


def get_media_transport_adapter() -> MediaTransportAdapter:
    """Factory resolving configured media transport adapter."""
    if settings.MEDIA_TRANSPORT_MODE == "sfu":
        return SFUMediaTransportAdapter()
    return P2PMediaTransportAdapter()

