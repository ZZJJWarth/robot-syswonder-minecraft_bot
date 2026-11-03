"""Exercise real ROS delivery through the external adapter into Scene MCP."""
import asyncio
import json
import time
from types import SimpleNamespace

from fastmcp import Client
import rclpy
from nav_msgs.msg import OccupancyGrid
from std_msgs.msg import String
from rclpy.qos import QoSProfile, DurabilityPolicy, ReliabilityPolicy

from scene_service import mcp_tools
from scene_service.state import ObjectRegistry
from scene_service.ingest.ros_subscribers import SubscribersHub, TopicSpec
from minecraft_scene_integration.objects import ExactObjectIngestor
from minecraft_scene_integration.runtime import ObjectSource
from minecraft_scene_integration.floors import FloorScope
from scene_service.object_mutations import ObjectMutationCoordinator


def test_native_observation_is_visible_through_scene_mcp_and_reconciles_removal():
    async def scenario():
        registry = ObjectRegistry()
        hub = SubscribersHub(
            [TopicSpec('occupancy_grid', '/minecraft_scene_test/grid', 'OccupancyGrid', 'latched')],
            node_name='minecraft_scene_test')
        await hub.start()
        source = ObjectSource(hub)
        source.subscribe(TopicSpec('objects', '/minecraft_scene_test/objects', 'String', 'latched'))
        node = rclpy.create_node('minecraft_scene_test_publisher')
        qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                         reliability=ReliabilityPolicy.RELIABLE)
        grid_pub = node.create_publisher(OccupancyGrid, '/minecraft_scene_test/grid', qos)
        objects_pub = node.create_publisher(String, '/minecraft_scene_test/objects', qos)
        ingestor = ExactObjectIngestor(source, registry)
        worker = asyncio.create_task(ingestor.run())
        object_id = 'minecraft_mod/minecraft:overworld@4,2,-3'
        now = time.time()
        observed = dict(frame_id='map', timestamp=now, objects=[
            dict(id=object_id, label='minecraft:chest', x=4.5, y=3.5, z=2.5,
                 yaw=0., last_seen_unix=now)])
        grid = OccupancyGrid()
        grid.header.frame_id = 'map'
        grid.info.resolution = 1.
        grid.info.width = grid.info.height = 1
        grid.data = [0]

        async def deliver(payload, present):
            for _ in range(60):
                grid_pub.publish(grid)
                objects_pub.publish(String(data=json.dumps(payload)))
                await asyncio.sleep(.1)
                assert not worker.done(), 'ingestor stopped before delivery completed'
                if (object_id in await registry.snapshot()) == present:
                    return
            raise AssertionError('ROS object delivery did not reconcile')

        try:
            await deliver(observed, True)
            mcp_tools.attach_state(registry=registry, hub=hub)
            async with Client(mcp_tools.mcp) as client:
                result = await client.call_tool('list_objects', {})
                value = result.structured_content
                if not isinstance(value, dict):
                    value = json.loads(result.content[0].text)
                value = value.get('result', value)
                assert [(o['id'], o['label']) for o in value['objects']] == [
                    (object_id, 'minecraft:chest')]
            await deliver(dict(frame_id='map', timestamp=time.time(), objects=[]), False)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            source.close()
            node.destroy_node()
            await hub.stop()
    asyncio.run(scenario())


def test_world_cache_is_scoped_across_floor_round_trip_through_ros_and_scene_mcp():
    async def scenario():
        registry = ObjectRegistry()
        hub = SubscribersHub(
            [TopicSpec('occupancy_grid', '/minecraft_floor_test/grid', 'OccupancyGrid', 'latched')],
            node_name='minecraft_floor_test')
        await hub.start()
        source = ObjectSource(hub)
        source.subscribe(TopicSpec('objects', '/minecraft_floor_test/objects', 'String', 'latched'))
        node = rclpy.create_node('minecraft_floor_test_publisher')
        qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                         reliability=ReliabilityPolicy.RELIABLE)
        grid_pub = node.create_publisher(OccupancyGrid, '/minecraft_floor_test/grid', qos)
        objects_pub = node.create_publisher(String, '/minecraft_floor_test/objects', qos)
        binding = dict(map_id='lab_1f', generation=1)
        coordinator = ObjectMutationCoordinator(
            registry=registry, detector=None,
            scene_graph_store=SimpleNamespace(invalidate_object=lambda _oid: None),
            live_binding=binding, ops_lock=asyncio.Lock(), semantic_hold={})
        floors = FloorScope({'floors': {
            name: {'cabin_bounds': {'dimension': 'minecraft:overworld',
                                   'min': [84, height, 25], 'max': [87, height + 3, 29]}}
            for name, height in [('lab_1f', -60), ('lab_3f', -50)]}})
        ingestor = ExactObjectIngestor(source, registry, coordinator=coordinator, floors=floors)
        worker = asyncio.create_task(ingestor.run())
        now = time.time()
        objects = [dict(id=f'minecraft_mod/minecraft:overworld@74,{height},20',
                        label='minecraft:chest', x=74.5, y=-20.5, z=height + .5,
                        yaw=0., last_seen_unix=now) for height in [-60, -50]]
        grid = OccupancyGrid()
        grid.header.frame_id = 'map'
        grid.info.resolution = 1.
        grid.info.width = grid.info.height = 1
        grid.data = [0]

        async def deliver(expected):
            for _ in range(60):
                grid_pub.publish(grid)
                objects_pub.publish(String(data=json.dumps(
                    dict(frame_id='map', timestamp=time.time(), objects=objects))))
                await asyncio.sleep(.1)
                assert not worker.done(), 'floor-scoped ingestor stopped'
                if set(await registry.snapshot()) == {expected}:
                    return
            raise AssertionError('wrong floor objects remained after ROS delivery')

        try:
            mcp_tools.attach_state(registry=registry, hub=hub)
            mcp_tools.attach_object_mutations(coordinator)
            async with Client(mcp_tools.mcp) as client:
                for generation, (map_id, expected) in enumerate([
                    ('lab_1f', objects[0]['id']), ('lab_3f', objects[1]['id']),
                    ('lab_1f', objects[0]['id']),
                ], 1):
                    async with coordinator.ops_lock:
                        registry.clear_objects()
                        binding.update(map_id=map_id, generation=generation)
                    await deliver(expected)
                    result = await client.call_tool('list_objects', {})
                    value = result.structured_content
                    if not isinstance(value, dict):
                        value = json.loads(result.content[0].text)
                    value = value.get('result', value)
                    assert value['map_id'] == map_id
                    assert [obj['id'] for obj in value['objects']] == [expected]
                    assert value['objects'][0]['last_seen_unix'] == now
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            mcp_tools.attach_object_mutations(None)
            source.close()
            node.destroy_node()
            await hub.stop()
    asyncio.run(scenario())
