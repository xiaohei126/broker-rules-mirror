#!/usr/bin/env python3
"""校验 rule/ 下产物结构，防止坏数据进入订阅。"""

import hashlib
import ipaddress
import json
import sys

DOMAIN_YAML = "rule/domain.yaml"
IP_YAML = "rule/ip.yaml"
DOMAIN_LIST = "rule/domain.list"
IP_LIST = "rule/ip.list"
META = "rule/upstream.json"

MIN_DOMAIN_RULES = 50
MIN_IP_RULES = 10


def fail(message):
    print(f"校验失败：{message}", flush=True)
    sys.exit(1)


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def check_hash(path, expected):
    actual = hashlib.sha256(read(path).encode("utf-8")).hexdigest()
    if actual != expected:
        fail(f"{path} 哈希不匹配：{actual} != {expected}")


def yaml_entries(path):
    lines = read(path).splitlines()
    if not lines or not lines[0].startswith("# source: "):
        fail(f"{path} 缺少来源头")
    payload_index = next(
        (index for index, line in enumerate(lines) if line.strip() == "payload:"), None
    )
    if payload_index is None:
        fail(f"{path} 缺少 payload:")

    entries = []
    for line in lines[payload_index + 1 :]:
        if not line.startswith("  - '"):
            fail(f"{path} 非法行：{line!r}")
        entries.append(line[5:-1])

    if len(entries) != len(set(entries)):
        fail(f"{path} 存在重复条目")
    return entries


def list_entries(path):
    entries = []
    for line in read(path).splitlines():
        if line.startswith("#") or not line.strip():
            continue
        entries.append(line)
    if len(entries) != len(set(entries)):
        fail(f"{path} 存在重复条目")
    return entries


def main():
    meta = json.loads(read(META))
    for path in (DOMAIN_YAML, IP_YAML, DOMAIN_LIST, IP_LIST):
        check_hash(path, meta["sha256"][path])

    domains = yaml_entries(DOMAIN_YAML)
    for entry in domains:
        value = entry[2:] if entry.startswith("+.") else entry
        if "*" in value or not value:
            fail(f"{DOMAIN_YAML} 非法域名：{entry}")

    ips = yaml_entries(IP_YAML)
    for entry in ips:
        try:
            ipaddress.ip_network(entry, strict=False)
        except ValueError:
            fail(f"{IP_YAML} 非法 CIDR：{entry}")

    for line in list_entries(DOMAIN_LIST):
        rule_type, _, value = line.partition(",")
        if rule_type not in ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD") or not value:
            fail(f"{DOMAIN_LIST} 非法规则：{line}")

    for line in list_entries(IP_LIST):
        parts = line.split(",")
        if len(parts) != 3 or parts[0] not in ("IP-CIDR", "IP-CIDR6"):
            fail(f"{IP_LIST} 非法规则：{line}")
        if parts[2] != "no-resolve":
            fail(f"{IP_LIST} 缺少 no-resolve：{line}")
        try:
            ipaddress.ip_network(parts[1], strict=False)
        except ValueError:
            fail(f"{IP_LIST} 非法 CIDR：{line}")

    if len(domains) < MIN_DOMAIN_RULES:
        fail(f"域名规则过少：{len(domains)}")
    if len(ips) < MIN_IP_RULES:
        fail(f"IP 规则过少：{len(ips)}")

    print(
        f"校验通过：{len(domains)} 条域名，{len(ips)} 条 IP，"
        f"上游 {meta['commit'][:7]}（{meta['updated']}）"
    )


if __name__ == "__main__":
    main()
