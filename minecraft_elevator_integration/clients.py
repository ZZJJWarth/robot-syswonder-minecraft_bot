import asyncio
import json
import os

import grpc
import atlas_pb2 as pb
import atlas_pb2_grpc as atlas_grpc
import robonix_contracts_pb2_grpc as contracts


class Capabilities:
    def __init__(self, config):
        self.consumer = config['robot_id']
        self.channel = grpc.insecure_channel(config.get('robot_atlas') or os.environ.get('ROBONIX_ATLAS', '127.0.0.1:50051'))
        self.atlas = atlas_grpc.AtlasStub(self.channel)
        self.edges = {}
        self.timeout = config.get('wait_timeout', 90)

    def endpoint(self, contract, transport):
        key = (contract, transport)
        # Providers can restart on a new endpoint while this adapter stays up.
        previous = self.edges.pop(key, None)
        if previous:
            self.atlas.DisconnectCapability(pb.DisconnectCapabilityRequest(channel_id=previous), timeout=2)
        found = self.atlas.Query(pb.QueryRequest(contract_id=contract, transport=transport), timeout=5)
        if len(found.providers) != 1:
            raise RuntimeError(f'exactly one provider is required for {contract}')
        edge = self.atlas.ConnectCapability(pb.ConnectCapabilityRequest(consumer_id=self.consumer,
            provider_id=found.providers[0].id, contract_id=contract, transport=transport), timeout=5)
        self.edges[key] = edge.channel_id
        return edge.endpoint

    def grpc(self, contract, method, request, timeout=None):
        address = self.endpoint(contract, pb.TRANSPORT_GRPC)
        channel = grpc.insecure_channel(address)
        try:
            name = ''.join(part.title().replace('_', '') for part in contract.split('/')) + 'Stub'
            stub = getattr(contracts, name)(channel)
            return getattr(stub, method)(request, timeout=timeout or self.timeout)
        finally:
            channel.close()

    def mcp(self, contract, tool, arguments=None):
        address = self.endpoint(contract, pb.TRANSPORT_MCP)
        async def invoke():
            from fastmcp import Client
            async with Client(address, timeout=self.timeout, init_timeout=5) as client:
                result = await client.call_tool(tool, arguments or {}, timeout=self.timeout)
            if result.is_error:
                raise RuntimeError(str(result.content))
            data = getattr(result, 'structured_content', None)
            if not isinstance(data, dict):
                data = json.loads(next(item.text for item in result.content if getattr(item, 'text', '')))
            return data.get('result', data)
        return asyncio.run(invoke())

    def close(self):
        try:
            for edge in self.edges.values():
                self.atlas.DisconnectCapability(pb.DisconnectCapabilityRequest(channel_id=edge), timeout=2)
        finally:
            self.channel.close()
