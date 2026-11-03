"""Compose the upstream Scene runtime with Minecraft-owned observation ingest."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import json
import os
from pathlib import Path

from scene_service import service, mcp_tools
from scene_service.ingest.ros_subscribers import _LatestSlot, topic_qos_policy
from robonix_api import Transport

from .objects import ExactObjectIngestor
from .floors import FloorScope

log = logging.getLogger(__name__)


class ObjectSource:
    def __init__(self, hub):
        self.hub = hub
        self.slot = _LatestSlot()
        self.subscription = None

    def latest(self, kind):
        return self.slot.read() if kind == 'objects' else self.hub.latest(kind)

    def lookup_transform_4x4(self, source, target):
        return self.hub.lookup_transform_4x4(source, target)

    def subscribe(self, spec):
        from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy, HistoryPolicy
        from std_msgs.msg import String

        reliability, durability, depth = topic_qos_policy(spec)
        qos = QoSProfile(
            history=HistoryPolicy.KEEP_LAST, depth=depth,
            reliability=(ReliabilityPolicy.BEST_EFFORT if reliability == 'best_effort'
                         else ReliabilityPolicy.RELIABLE),
            durability=(DurabilityPolicy.TRANSIENT_LOCAL if durability == 'transient_local'
                        else DurabilityPolicy.VOLATILE),
        )
        self.subscription = self.hub._node.create_subscription(
            String, spec.topic, self.slot.write, qos)
        log.info('[minecraft-scene] native observations subscribed on %s', spec.topic)

    def close(self):
        if self.subscription is not None and self.hub._node is not None:
            from rclpy.impl.implementation_singleton import rclpy_implementation
            with contextlib.suppress(rclpy_implementation.InvalidHandle):
                self.hub._node.destroy_subscription(self.subscription)
        self.subscription = None


async def ingest():
    # Upstream Scene has no external observation writer. The Minecraft
    # deployment composes its runtime using these existing in-process objects;
    # it does not replace or patch any upstream functions.
    config_path = os.environ.get('SCENE_MINECRAFT_ELEVATOR_CONFIG')
    floors = FloorScope(json.loads(Path(config_path).read_text())) if config_path else None
    while (mcp_tools._REGISTRY is None or mcp_tools._HUB is None
           or mcp_tools._OBJECT_MUTATIONS is None):
        await asyncio.sleep(.1)
    source = ObjectSource(mcp_tools._HUB)
    try:
        while source.subscription is None:
            spec = await asyncio.to_thread(
                service._resolve_one_contract, Transport.ROS2, 'objects',
                'robonix/primitive/perception/objects', 'String')
            if spec is not None:
                source.subscribe(spec)
            else:
                await asyncio.sleep(1)
        await ExactObjectIngestor(source, mcp_tools._REGISTRY,
                                 coordinator=mcp_tools._OBJECT_MUTATIONS, floors=floors).run()
    finally:
        source.close()


async def run():
    scene_task = asyncio.create_task(service._run(), name='scene')
    object_task = asyncio.create_task(ingest(), name='minecraft-objects')
    try:
        done, _ = await asyncio.wait((scene_task, object_task),
                                     return_when=asyncio.FIRST_COMPLETED)
        if object_task in done:
            try:
                object_task.result()
            except Exception as error:
                service._lifecycle.mark_runtime_failed(error)
                service._lifecycle.request_process_shutdown()
                raise
            raise RuntimeError('Minecraft object ingest stopped unexpectedly')
        await scene_task
    finally:
        object_task.cancel()
        await asyncio.gather(object_task, return_exceptions=True)
        if not scene_task.done():
            service._lifecycle.request_process_shutdown()
        await scene_task
