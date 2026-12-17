"""What every pairing front end (winpair, the Android app) does once the
Muse app hands over credentials: verify them and save pairing.json; and a
fresh random identity for a device that has none."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from musegadget import config, identity, muse_api, network
from musegadget.ble_setup import Credentials, ProvisionFailed

log = logging.getLogger(__name__)


class AlreadyPaired(Exception):
    """The state dir holds a pairing whose tokens a new identity would orphan."""


class Network:
    """ble_setup's network view: online check through the proxy pool."""
    is_online = staticmethod(network.is_online)
    current_connection_entry = staticmethod(network.current_connection_entry)


def random_identity(state: Path) -> identity.Identity:
    """A fresh random locally administered identity, like official Linux musegadget."""
    if config.load_json(config.PAIRING_FILE, state):
        raise AlreadyPaired(
            f"state dir {state} already holds a pairing; a new identity would orphan "
            "its tokens. Move the state dir aside to pair as a new device.")
    mac = identity.generate_mac()
    config.save_json(config.IDENTITY_FILE, {"mac": mac}, state)
    log.info("random identity %s", mac)
    return identity.load_or_create(state)


def verify_and_save(credentials: Credentials, commit, node_id: str,
                    sdk_token: str | None, state: Path) -> None:
    """Check the device token against the Muse API, then save pairing.json."""
    api_url = credentials.api_url if credentials.api_url.startswith("https://") else ""
    api_url_v2 = credentials.api_url_v2 if credentials.api_url_v2.startswith("https://") else ""
    vms, status = muse_api.fetch_vms_with_status(
        credentials.access_token, muse_api.api_root(api_url_v2))
    if not vms:
        log.warning("device token check failed (HTTP %s, %d VMs)", status, len(vms))
        raise ProvisionFailed("auth_failed")
    record = {
        "access_token": credentials.access_token,
        "refresh_token": credentials.refresh_token,
        "token_type": "device",
        "username": credentials.username,
        "api_url": api_url,
        "api_url_v2": api_url_v2,
        "noise_host": credentials.noise_host,
        "access_token_saved_at": int(time.time()),
        "sdk_token_hint": config.sdk_token_hint(sdk_token),
        "node_id": node_id,
    }
    if credentials.preferred_vm_id:
        record["preferred_vm_id"] = credentials.preferred_vm_id

    def save() -> bool:
        config.save_pairing(record, state)
        return True

    if not commit(save):
        raise ProvisionFailed("error_storage")
    log.info("pairing saved for %s (%d VM(s) verified)", node_id, len(vms))
