#!/usr/bin/env python3
"""Read Chronos gRPC snapshots only; never publish observations or launch devices."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import grpc
import grpc_tools
from google.protobuf.empty_pb2 import Empty


def main():
    """Generate bindings from this workspace and display bounded, read-only snapshots."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default="127.0.0.1:50094")
    parser.add_argument("--seconds", type=float, default=60)
    args = parser.parse_args()
    root = Path("/home/warth/Desktop/build/robonix")
    sources = list(root.glob("target/debug/build/robonix-chronos-*/out/robonix_contracts.proto"))
    if not sources:
        parser.error("Chronos generated proto missing; build robonix-chronos first")
    generated = max(sources, key=lambda p: p.stat().st_mtime_ns).parent
    states = {0: "Initializing", 1: "Tracking", 2: "Holdover", 3: "Reset", 4: "Unsynced", 5: "Fault"}
    with tempfile.TemporaryDirectory(prefix="chronos-watch-") as temporary:
        subprocess.run([sys.executable, "-m", "grpc_tools.protoc",
                        f"-I{generated}", f"-I{Path(grpc_tools.__file__).parent / '_proto'}",
                        f"--python_out={temporary}", f"--grpc_python_out={temporary}",
                        *map(str, generated.glob("*.proto"))], check=True)
        sys.path.insert(0, temporary)
        import robonix_contracts_pb2_grpc as contracts
        with grpc.insecure_channel(args.endpoint) as channel:
            quality = contracts.RobonixSystemChronosQualityStub(channel).Quality(Empty(), timeout=5)
            try:
                snapshot = next(quality)
                print(f"reference verified={snapshot.reference.verified}", flush=True)
            finally:
                quality.cancel()
            stream = contracts.RobonixSystemChronosConversionModelsStub(channel).ConversionModels(
                Empty(), timeout=args.seconds)
            last_print = 0
            previous = None
            try:
                for snapshot in stream:
                    identity = tuple((d.domain_id, d.state, d.has_model, d.generation) for d in snapshot.domains)
                    now = time.monotonic()
                    if identity == previous and now - last_print < 1:
                        continue
                    previous, last_print = identity, now
                    for domain in snapshot.domains:
                        print(f"{domain.domain_id}: {states.get(domain.state, domain.state)} "
                              f"has_model={domain.has_model} generation={domain.generation} "
                              f"version={domain.model_version} samples={domain.model.sample_count} "
                              f"rate_adjust_ppb={domain.model.rate_adjust_ppb} "
                              f"uncertainty_ns={domain.model.uncertainty_ns} reason={domain.reason}", flush=True)
            except grpc.RpcError as error:
                if error.code() != grpc.StatusCode.DEADLINE_EXCEEDED:
                    raise
            finally:
                stream.cancel()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except grpc.RpcError as error:
        print(f"gRPC failed: {error.code().name}: {error.details()}", file=sys.stderr)
        sys.exit(1)
