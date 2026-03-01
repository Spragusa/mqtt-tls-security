import argparse
import json
import ssl
import time
import uuid
from pathlib import Path

import paho.mqtt.client as mqtt


BROKER_HOST = "localhost"
TOPIC = "grandmarina/sensors/test/telemetry"


def build_client(tls_enabled: bool, ca_path: str | None, no_ca: bool):
    client = mqtt.Client(client_id=f"exp-{uuid.uuid4()}", protocol=mqtt.MQTTv311)

    if tls_enabled:
        # TLS is on port 8883
        if no_ca:
            # Dangerous mode: encrypts but does not verify broker identity
            client.tls_set(cert_reqs=ssl.CERT_NONE, tls_version=ssl.PROTOCOL_TLS_CLIENT)
            client.tls_insecure_set(True)
        else:
            if not ca_path:
                raise ValueError("TLS enabled but no CA path provided.")
            ca = Path(ca_path)
            if not ca.exists():
                raise FileNotFoundError(f"CA certificate not found: {ca}")
            client.tls_set(
                ca_certs=str(ca),
                cert_reqs=ssl.CERT_REQUIRED,
                tls_version=ssl.PROTOCOL_TLS_CLIENT,
            )

    return client


def connect_only(tls_enabled: bool, ca_path: str | None, no_ca: bool):
    port = 8883 if tls_enabled else 1883
    client = build_client(tls_enabled, ca_path, no_ca)

    result = {"status": "UNKNOWN", "error": None}
    try:
        client.connect(BROKER_HOST, port, keepalive=60)
        client.loop_start()
        time.sleep(0.5)
        result["status"] = "SUCCESS"
    except Exception as e:
        result["status"] = "FAILED"
        result["error"] = str(e)
    finally:
        try:
            client.loop_stop()
            client.disconnect()
        except Exception:
            pass

    return result


def publish_messages(tls_enabled: bool, ca_path: str | None, no_ca: bool, count: int):
    port = 8883 if tls_enabled else 1883
    client = build_client(tls_enabled, ca_path, no_ca)
    client.connect(BROKER_HOST, port, keepalive=60)

    client.loop_start()
    time.sleep(0.2)

    for i in range(count):
        payload = {
            "device_id": "test-sensor-001",
            "pressure_psi": round(80 + (i * 0.7), 2),
            "flow_gpm": round(40 + (i * 0.5), 2),
            "ts": time.time(),
        }
        client.publish(TOPIC, json.dumps(payload), qos=0)
        time.sleep(0.2)

    client.loop_stop()
    client.disconnect()


def latency_test(tls_enabled: bool, ca_path: str | None, no_ca: bool, count: int):
    port = 8883 if tls_enabled else 1883
    client = build_client(tls_enabled, ca_path, no_ca)

    latencies = []
    expected = count

    def on_message(_client, _userdata, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8"))
            sent = float(data["sent_ts"])
            latencies.append((time.time() - sent) * 1000.0)
        except Exception:
            pass

    client.on_message = on_message
    client.connect(BROKER_HOST, port, keepalive=60)
    client.subscribe("grandmarina/latency/test", qos=0)
    client.loop_start()
    time.sleep(0.2)

    for i in range(count):
        payload = {"i": i, "sent_ts": time.time()}
        client.publish("grandmarina/latency/test", json.dumps(payload), qos=0)
        if (i + 1) % 10 == 0:
            print(f"  Sent {i+1}/{count} messages...")
        time.sleep(0.02)

    # Wait for remaining to arrive
    deadline = time.time() + 5
    while len(latencies) < expected and time.time() < deadline:
        time.sleep(0.05)

    client.loop_stop()
    client.disconnect()

    if not latencies:
        raise RuntimeError("No latency measurements received. Is a broker running?")

    latencies.sort()
    avg = sum(latencies) / len(latencies)
    return {
        "messages_sent": count,
        "messages_measured": len(latencies),
        "avg_ms": avg,
        "min_ms": latencies[0],
        "max_ms": latencies[-1],
    }


def stress_test(tls_enabled: bool, ca_path: str | None, no_ca: bool, rate: int, duration: int):
    port = 8883 if tls_enabled else 1883
    client = build_client(tls_enabled, ca_path, no_ca)

    errors = 0
    sent = 0
    start = time.time()

    client.connect(BROKER_HOST, port, keepalive=60)
    client.loop_start()
    time.sleep(0.2)

    interval = 1.0 / float(rate)
    next_send = time.time()

    while time.time() - start < duration:
        now = time.time()
        if now >= next_send:
            payload = {"device_id": "stress-sensor", "sent_ts": now, "n": sent}
            try:
                info = client.publish("grandmarina/stress/test", json.dumps(payload), qos=0)
                # If publish fails immediately, count as error
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    errors += 1
                sent += 1
            except Exception:
                errors += 1
            next_send += interval
        else:
            time.sleep(min(0.001, next_send - now))

    client.loop_stop()
    client.disconnect()

    elapsed = time.time() - start
    actual_rate = sent / elapsed if elapsed > 0 else 0
    success_rate = ((sent - errors) / sent) * 100 if sent > 0 else 0
    status = "SUCCESS" if actual_rate >= (rate * 0.95) and errors == 0 else "DEGRADED"

    return {
        "target_rate": rate,
        "actual_rate": actual_rate,
        "messages_sent": sent,
        "errors": errors,
        "success_rate_pct": success_rate,
        "status": status,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", required=True, choices=["publish", "connect", "latency", "stress"])
    p.add_argument("--tls", required=True, choices=["on", "off"])
    p.add_argument("--count", type=int, default=5)
    p.add_argument("--rate", type=int, default=10)
    p.add_argument("--duration", type=int, default=30)
    p.add_argument("--no-ca", action="store_true", help="Disable certificate verification (DANGEROUS)")
    p.add_argument("--ca", default="certs/ca.pem", help="Path to CA cert (default: certs/ca.pem)")
    args = p.parse_args()

    tls_enabled = args.tls == "on"
    ca_path = None if args.no_ca else args.ca

    if args.mode == "publish":
        publish_messages(tls_enabled, ca_path, args.no_ca, args.count)
        print("DONE: published messages.")
    elif args.mode == "connect":
        print(connect_only(tls_enabled, ca_path, args.no_ca))
    elif args.mode == "latency":
        print(latency_test(tls_enabled, ca_path, args.no_ca, args.count))
    elif args.mode == "stress":
        print(stress_test(tls_enabled, ca_path, args.no_ca, args.rate, args.duration))


if __name__ == "__main__":
    main()
