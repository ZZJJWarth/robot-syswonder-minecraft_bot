#!/usr/bin/env python3
"""Run the elevator skill against the already-running annotated-map deployment."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--implementation', type=Path, default=root.parent.parent / 'elevator—impl')
    parser.add_argument('--diagnostic-grpc', action='store_true',
                        help='Explicitly bypass Pilot for a direct gRPC diagnostic ride')
    args = parser.parse_args()
    implementation = args.implementation.absolute()
    sys.path.insert(0, str(implementation / 'rbnx-build/codegen/proto_gen'))
    import grpc
    import atlas_pb2 as pb
    import atlas_pb2_grpc as atlas_grpc
    import lifecycle_pb2
    import robonix_contracts_pb2_grpc as contracts
    config = json.loads(args.config.read_text())
    if args.diagnostic_grpc:
        config['request_mode'] = 'grpc'
    endpoint = config.get('robot_atlas', '127.0.0.1:50051')
    env = dict(os.environ, ROBONIX_ATLAS=endpoint, ROBONIX_PROVIDER_BIND_HOST='127.0.0.1',
               ROBONIX_ADVERTISE_HOST='127.0.0.1')
    env['PYTHONPATH'] = os.pathsep.join([str(root), str(root.parent / 'primitive-syswonder-minecraft_bot-rbnx'),
                                       env.get('PYTHONPATH', '')])
    with tempfile.TemporaryDirectory(prefix='elevator-ride-') as temporary:
        directory = Path(temporary)
        config['result_file'] = str(directory / 'result.json')
        config_file = directory / 'ride.json'
        config_file.write_text(json.dumps(config))
        with grpc.insecure_channel(endpoint) as channel:
            providers = atlas_grpc.AtlasStub(channel).Query(
                pb.QueryRequest(id='elevator_robot'), timeout=3).providers
            if any(provider.state != pb.STATE_TERMINATED for provider in providers):
                raise RuntimeError('elevator_robot is already running')
        process = subprocess.Popen(['bash', str(implementation / 'scripts/start-robot.sh')], env=env)
        try:
            with grpc.insecure_channel(endpoint) as channel:
                atlas = atlas_grpc.AtlasStub(channel)
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError('elevator skill exited before initialization')
                    found = atlas.Query(pb.QueryRequest(id='elevator_robot',
                        contract_id='robonix/lifecycle/driver', transport=pb.TRANSPORT_GRPC), timeout=3).providers
                    if found and found[0].state == pb.STATE_REGISTERED:
                        break
                    time.sleep(0.1)
                else:
                    raise TimeoutError('elevator skill did not initialize')
                edge = atlas.ConnectCapability(pb.ConnectCapabilityRequest(consumer_id='elevator-ride-cli',
                    provider_id='elevator_robot', contract_id='robonix/lifecycle/driver',
                    transport=pb.TRANSPORT_GRPC), timeout=3)
                try:
                    with grpc.insecure_channel(edge.endpoint) as rpc:
                        driver = contracts.RobonixLifecycleDriverStub(rpc)
                        for command in (0, 1):
                            response = driver.Driver(lifecycle_pb2.Driver_Request(command=command,
                                config_json=json.dumps(dict(config_file=str(config_file)))), timeout=10)
                            if not response.ok:
                                raise RuntimeError(response.error)
                    deadline = (time.monotonic() + config.get('wait_timeout', 90) * 5
                                + config.get('model_timeout', 90))
                    while time.monotonic() < deadline:
                        if Path(config['result_file']).exists():
                            result = json.loads(Path(config['result_file']).read_text())
                            print(json.dumps(result, indent=2, ensure_ascii=False))
                            if not result['ok']:
                                raise RuntimeError(result['detail'])
                            return
                        if process.poll() is not None:
                            raise RuntimeError('elevator skill exited during the ride')
                        time.sleep(0.2)
                    raise TimeoutError('elevator ride timed out')
                finally:
                    try:
                        with grpc.insecure_channel(edge.endpoint) as rpc:
                            response = contracts.RobonixLifecycleDriverStub(rpc).Driver(
                                lifecycle_pb2.Driver_Request(command=3), timeout=25)
                            if not response.ok:
                                raise RuntimeError(response.error)
                    finally:
                        atlas.DisconnectCapability(
                            pb.DisconnectCapabilityRequest(channel_id=edge.channel_id), timeout=3)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == '__main__':
    main()
