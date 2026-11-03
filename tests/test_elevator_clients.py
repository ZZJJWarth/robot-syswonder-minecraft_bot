import unittest
from types import SimpleNamespace
from unittest.mock import patch

from minecraft_elevator_integration.clients import Capabilities, pb


class ConnectionTests(unittest.TestCase):
    def test_provider_restart_refreshes_endpoint_without_retaining_old_channels(self):
        with patch('minecraft_elevator_integration.clients.grpc.insecure_channel') as channel, \
             patch('minecraft_elevator_integration.clients.atlas_grpc.AtlasStub') as stub:
            atlas = stub.return_value
            atlas.Query.return_value = SimpleNamespace(providers=[SimpleNamespace(id='scene')])
            atlas.ConnectCapability.side_effect = [
                SimpleNamespace(channel_id='old', endpoint='http://127.0.0.1:10001/mcp'),
                SimpleNamespace(channel_id='new', endpoint='http://127.0.0.1:10002/mcp'),
            ]
            client = Capabilities({'robot_id': 'robot'})
            contract = 'robonix/system/scene/list_regions'
            self.assertEqual(client.endpoint(contract, pb.TRANSPORT_MCP), 'http://127.0.0.1:10001/mcp')
            self.assertEqual(client.endpoint(contract, pb.TRANSPORT_MCP), 'http://127.0.0.1:10002/mcp')
            self.assertEqual(atlas.DisconnectCapability.call_args.args[0].channel_id, 'old')
            client.close()
            self.assertEqual([call.args[0].channel_id for call in atlas.DisconnectCapability.call_args_list],
                             ['old', 'new'])
            channel.return_value.close.assert_called_once()
