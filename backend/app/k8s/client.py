"""Kubernetes API connection handling.

Clients are created lazily: the HTTP server can start (and serve auth/task
history) even while the cluster API is temporarily unreachable.  Creation
failures are logged and surfaced as 502/503 by the API layer, never as a
stack trace containing credentials.
"""

from __future__ import annotations

import logging
import threading
from typing import Optional

from kubernetes import client
from kubernetes import config as k8s_config
from kubernetes.config.config_exception import ConfigException

from ..config import Settings

logger = logging.getLogger(__name__)


class K8sUnavailable(RuntimeError):
    """Kubernetes integration is disabled or the API server is not reachable."""


class K8sRequestError(RuntimeError):
    def __init__(self, operation: str, status: Optional[int], reason: str) -> None:
        super().__init__(f"{operation} failed ({status}): {reason}")
        self.operation = operation
        self.status = status
        self.reason = reason


class K8sConnection:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self._batch: Optional[client.BatchV1Api] = None
        self._core: Optional[client.CoreV1Api] = None

    def _ensure_loaded(self) -> None:
        if self._batch is not None and self._core is not None:
            return
        with self._lock:
            if self._batch is not None and self._core is not None:
                return
            mode = self.settings.k8s_mode
            if mode == "disabled":
                raise K8sUnavailable("kubernetes integration is disabled (TM_K8S_MODE=disabled)")
            try:
                if mode in {"auto", "in-cluster"}:
                    try:
                        k8s_config.load_incluster_config()
                        logger.info("loaded in-cluster kubernetes config")
                    except ConfigException:
                        if mode == "in-cluster":
                            raise K8sUnavailable("not running inside a cluster (in-cluster config failed)")
                        path = self.settings.kubeconfig_path or None
                        k8s_config.load_kube_config(config_file=path)
                        logger.info("loaded kubeconfig from %s", path or "default location")
                else:
                    path = self.settings.kubeconfig_path or None
                    k8s_config.load_kube_config(config_file=path)
                    logger.info("loaded kubeconfig from %s", path or "default location")
            except K8sUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001 - config errors vary by client version
                raise K8sUnavailable(f"unable to configure kubernetes client: {exc}") from exc

            # Do not copy the global config dict into every client; the Python
            # client is process-global and thread-safe for the calls we use.
            self._batch = client.BatchV1Api()
            self._core = client.CoreV1Api()

    @property
    def batch(self) -> client.BatchV1Api:
        self._ensure_loaded()
        assert self._batch is not None
        return self._batch

    @property
    def core(self) -> client.CoreV1Api:
        self._ensure_loaded()
        assert self._core is not None
        return self._core

    def reset(self) -> None:
        """Drop clients so the next call reloads config (used after errors)."""
        with self._lock:
            self._batch = None
            self._core = None
