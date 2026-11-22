#!/usr/bin/env python3
"""
从 forecho/broker-rules 拉取 Surge 格式的券商规则，拆成域名 / IP 两套产物。

数据来源：forecho/broker-rules（AGPL-3.0），按 commit SHA 固定版本。

产物：
  rule/domain.yaml  Clash/mihomo  rule-provider（behavior: domain）
  rule/ip.yaml      Clash/mihomo  rule-provider（behavior: ipcidr）
  rule/domain.list  Surge RULE-SET / mihomo classical
  rule/ip.list      Surge RULE-SET（每行 no-resolve）
  rule/upstream.json  上游版本、条数与产物哈希

用法：python3 scripts/split.py [--force]
"""

import argparse
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

UPSTREAM_REPO = "forecho/broker-rules"
UPSTREAM_BRANCH = "main"
UPSTREAM_RULE_PATH = "rule/Surge/Broker.list"
UPSTREAM_NAME = "Broker"

CUSTOM_RULE_PATH = "source/custom.list"

OUT_DOMAIN_YAML = "rule/domain.yaml"
OUT_IP_YAML = "rule/ip.yaml"
OUT_DOMAIN_LIST = "rule/domain.list"
OUT_IP_LIST = "rule/ip.list"
OUT_META = "rule/upstream.json"

MIN_DOMAIN_RULES = 50
MIN_IP_RULES = 10
REGRESSION_RATIO = 0.02
REGRESSION_MIN = 3

MODIFIED_DATE = "2026-11-22"

DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9._-]*[a-z0-9])?$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
HEADER_RE = re.compile(r"^#\s*([A-Z0-9-]+)\s*:\s*(\S+)\s*$")
COUNT_KEYS = {"DOMAIN-SUFFIX", "DOMAIN", "DOMAIN-KEYWORD", "IP-CIDR", "IP-CIDR6", "TOTAL"}


class DataError(RuntimeError):
    """上游数据或校验失败，必须终止且不写文件。"""


def log(message):
    print(message, flush=True)


def fetch(url, attempts=3):
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "broker-rules-mirror/2.0"}
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read().decode("utf-8")
        except Exception as error:  # noqa: BLE001 - 任何网络/解码错误都重试
            last_error = error
            log(f"  fetch failed ({attempt}/{attempts}): {url} -> {error}")
            if attempt < attempts:
                time.sleep(2 ** (attempt - 1))
    raise DataError(f"下载失败：{url}（{last_error}）")


def resolve_upstream_commit():
    try:
        result = subprocess.run(
            [
                "git",
                "ls-remote",
                "--exit-code",
                "--refs",
                f"https://github.com/{UPSTREAM_REPO}",
                f"refs/heads/{UPSTREAM_BRANCH}",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        if result.returncode == 0 and len(lines) == 1:
            sha = lines[0].split()[0]
            if COMMIT_RE.match(sha):
                return sha
    except Exception as error:  # noqa: BLE001
        log(f"git ls-remote 失败：{error}")

    data = fetch(
        f"https://api.github.com/repos/{UPSTREAM_REPO}/commits/{UPSTREAM_BRANCH}"
    )
    sha = json.loads(data)["sha"]
    if not COMMIT_RE.match(sha):
        raise DataError(f"无法确定上游 commit：{sha!r}")
    return sha


def normalize_domain(value):
    domain = value.strip().lower().lstrip(".")
    if not domain or not DOMAIN_RE.match(domain):
        raise DataError(f"非法域名：{value!r}")
    return domain


def parse_ip(value, flags):
    try:
        network = ipaddress.ip_network(value.strip(), strict=False)
    except ValueError as error:
        raise DataError(f"非法 CIDR：{value!r}（{error}）") from error

    if not flags:
        raise DataError(
            f"IP 规则缺少 no-resolve：{value}；本订阅只接受 no-resolve 型 IP 规则"
        )
    if len(flags) > 1 or flags[0].lower() != "no-resolve":
        raise DataError(f"未知 IP 规则参数：{value},{','.join(flags)}")
    return network


def parse_rules(text, origin, allow_keyword=True):
    """解析 Surge ruleset 正文，返回去重前的集合。"""
    domains, suffixes, keywords, networks = set(), set(), set(), set()
    declared = {}
    updated = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("#"):
            match = HEADER_RE.match(stripped)
            if match:
                key, value = match.group(1).upper(), match.group(2)
                if key == "UPDATED":
                    updated = value
                elif key in COUNT_KEYS and value.isdigit():
                    declared[key] = int(value)
            continue

        line = stripped.split("#", 1)[0].strip()
        if not line:
            continue

        parts = [part.strip() for part in line.split(",")]
        rule_type = parts[0].upper()

        if rule_type == "DOMAIN" and len(parts) == 2:
            domains.add(normalize_domain(parts[1]))
        elif rule_type == "DOMAIN-SUFFIX" and len(parts) == 2:
            suffixes.add(normalize_domain(parts[1]))
        elif rule_type == "DOMAIN-KEYWORD" and len(parts) == 2:
            if not allow_keyword:
                raise DataError(f"{origin}: 不允许 DOMAIN-KEYWORD：{line}")
            keyword = parts[1].strip().lower()
            if not keyword or not DOMAIN_RE.match(keyword):
                raise DataError(f"{origin}: 非法关键词：{line}")
            keywords.add(keyword)
        elif rule_type in ("IP-CIDR", "IP-CIDR6") and len(parts) >= 2:
            networks.add((str(parse_ip(parts[1], parts[2:])), rule_type))
        else:
            raise DataError(f"{origin}: 未知或不支持的规则：{line}")

    return {
        "domains": domains,
        "suffixes": suffixes,
        "keywords": keywords,
        "networks": networks,
        "declared": declared,
        "updated": updated,
    }


def check_upstream(data, updated):
    declared = data["declared"]
    actual = {
        "DOMAIN-SUFFIX": len(data["suffixes"]),
        "DOMAIN": len(data["domains"]),
        "DOMAIN-KEYWORD": len(data["keywords"]),
        "IP-CIDR": sum(1 for _, kind in data["networks"] if kind == "IP-CIDR"),
        "IP-CIDR6": sum(1 for _, kind in data["networks"] if kind == "IP-CIDR6"),
    }
    total = sum(actual.values())

    if "TOTAL" not in declared:
        raise DataError("上游头部缺少 TOTAL 计数")
    if declared["TOTAL"] != total:
        raise DataError(f"上游 TOTAL={declared['TOTAL']}，实际解析 {total} 条")

    for key, count in declared.items():
        if key == "TOTAL":
            continue
        if key not in actual:
            raise DataError(f"上游头部出现未知计数类型：{key}")
        if actual[key] != count:
            raise DataError(f"上游 {key} 声明 {count} 条，实际 {actual[key]} 条")

    if actual["DOMAIN-SUFFIX"] + actual["DOMAIN"] < MIN_DOMAIN_RULES:
        raise DataError(f"域名规则过少：{actual['DOMAIN-SUFFIX'] + actual['DOMAIN']} 条")
    if actual["IP-CIDR"] + actual["IP-CIDR6"] < MIN_IP_RULES:
        raise DataError(f"IP 规则过少：{actual['IP-CIDR'] + actual['IP-CIDR6']} 条")
    if not updated:
        log("警告：上游头部缺少 UPDATED 日期")


def dedupe_domains(domains, suffixes):
    suffix_set = set(suffixes)
    kept_domains = {
        domain
        for domain in domains
        if not any(domain == suffix or domain.endswith("." + suffix) for suffix in suffix_set)
    }
    kept_suffixes = {
        suffix
        for suffix in suffix_set
        if not any(
            suffix != other and suffix.endswith("." + other) for other in suffix_set
        )
    }
    return kept_domains, kept_suffixes


def dedupe_networks(networks):
    parsed = [(ipaddress.ip_network(cidr), cidr, kind) for cidr, kind in networks]
    kept = set()
    for network, cidr, kind in parsed:
        if any(
            network != other
            and network.version == other.version
            and network.subnet_of(other)
            for other, _, _ in parsed
        ):
            continue
        kept.add((str(network), kind))
    return kept


def sort_key(item):
    cidr, _ = item
    network = ipaddress.ip_network(cidr)
    return (network.version, int(network.network_address), network.prefixlen)


def sha256(data):
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def render_header(commit, updated):
    return (
        f"# source: {UPSTREAM_REPO}@{commit}\n"
        f"# upstream-updated: {updated or 'unknown'}\n"
        f"# modified: xiaohei126/broker-rules-mirror (split/dedupe, {MODIFIED_DATE}), AGPL-3.0\n"
    )


def render_domain_yaml(commit, updated, suffixes, domains):
    lines = [render_header(commit, updated).rstrip("\n"), "payload:"]
    for suffix in sorted(suffixes):
        lines.append(f"  - '+.{suffix}'")
    for domain in sorted(domains):
        lines.append(f"  - '{domain}'")
    return "\n".join(lines) + "\n"


def render_ip_yaml(commit, updated, networks):
    lines = [render_header(commit, updated).rstrip("\n"), "payload:"]
    for cidr, _ in sorted(networks, key=sort_key):
        lines.append(f"  - '{cidr}'")
    return "\n".join(lines) + "\n"


def render_domain_list(commit, updated, suffixes, domains, keywords):
    lines = [
        render_header(commit, updated).rstrip("\n"),
    ]
    rule_lines = [f"DOMAIN,{domain}" for domain in domains]
    rule_lines += [f"DOMAIN-KEYWORD,{keyword}" for keyword in keywords]
    rule_lines += [f"DOMAIN-SUFFIX,{suffix}" for suffix in suffixes]
    lines.extend(sorted(rule_lines))
    return "\n".join(lines) + "\n"


def render_ip_list(commit, updated, networks):
    lines = [render_header(commit, updated).rstrip("\n")]
    rule_lines = [
        f"{kind},{cidr},no-resolve" for cidr, kind in sorted(networks, key=sort_key)
    ]
    lines.extend(sorted(rule_lines))
    return "\n".join(lines) + "\n"


def read_existing_baseline():
    """用现有产物反推归一化后的集合，作为回归基线。"""
    if not os.path.exists(OUT_DOMAIN_LIST):
        return None

    with open(OUT_DOMAIN_LIST, encoding="utf-8") as handle:
        domain_data = parse_rules(handle.read(), "baseline:domain.list")
    with open(OUT_IP_LIST, encoding="utf-8") as handle:
        ip_data = parse_rules(handle.read(), "baseline:ip.list")

    domains, suffixes = dedupe_domains(
        domain_data["domains"], domain_data["suffixes"]
    )
    networks = dedupe_networks(ip_data["networks"])
    return domains, suffixes, domain_data["keywords"], networks


def check_regression(baseline, domains, suffixes, keywords, networks, force):
    if baseline is None:
        return

    base_domains, base_suffixes, base_keywords, base_networks = baseline
    base_domain_set = {("d", value) for value in base_domains}
    base_domain_set |= {("s", value) for value in base_suffixes}
    base_domain_set |= {("k", value) for value in base_keywords}
    new_domain_set = {("d", value) for value in domains}
    new_domain_set |= {("s", value) for value in suffixes}
    new_domain_set |= {("k", value) for value in keywords}

    lost_domains = sorted(base_domain_set - new_domain_set)
    lost_networks = sorted(base_networks - networks)

    allowed_domains = max(REGRESSION_MIN, int(len(base_domain_set) * REGRESSION_RATIO))
    allowed_networks = max(REGRESSION_MIN, int(len(base_networks) * REGRESSION_RATIO))

    if lost_domains:
        log(f"域名规则变化：丢失 {len(lost_domains)} 条")
        for kind, value in lost_domains[:20]:
            log(f"  - [{kind}] {value}")
    if lost_networks:
        log(f"IP 规则变化：丢失 {len(lost_networks)} 条")
        for cidr, _ in lost_networks[:20]:
            log(f"  - {cidr}")

    problems = []
    if len(lost_domains) > allowed_domains:
        problems.append(f"域名规则丢失 {len(lost_domains)} 条（阈值 {allowed_domains}）")
    if len(lost_networks) > allowed_networks:
        problems.append(f"IP 规则丢失 {len(lost_networks)} 条（阈值 {allowed_networks}）")

    if problems and not force:
        raise DataError(
            "规则数量异常下降，已阻止发布：" + "；".join(problems) + "（确认无误后加 --force）"
        )
    if problems:
        log("警告：已按 --force 忽略数量下降：" + "；".join(problems))


def write_all(files):
    os.makedirs("rule", exist_ok=True)
    temp_dir = tempfile.mkdtemp(prefix=".tmp-", dir="rule")
    try:
        staged = []
        for path, content in files.items():
            temp_path = os.path.join(temp_dir, os.path.basename(path))
            with open(temp_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
            staged.append((temp_path, path))

        backups = {}
        for path in files:
            if os.path.exists(path):
                with open(path, "rb") as handle:
                    backups[path] = handle.read()
            else:
                backups[path] = None

        try:
            for temp_path, path in staged:
                os.replace(temp_path, path)
        except Exception as error:  # noqa: BLE001 - 任何替换失败都整组回滚
            for path, old_content in backups.items():
                if old_content is None:
                    if os.path.exists(path):
                        os.unlink(path)
                else:
                    with open(path, "wb") as handle:
                        handle.write(old_content)
            raise DataError(f"写入失败，已回滚到旧产物：{error}") from error
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="同步并拆分券商规则")
    parser.add_argument(
        "--force", action="store_true", help="允许规则数量异常下降（人工确认后使用）"
    )
    args = parser.parse_args()

    commit = resolve_upstream_commit()
    log(f"上游 {UPSTREAM_REPO}@{commit}")

    sources = [
        f"https://raw.githubusercontent.com/{UPSTREAM_REPO}/{commit}/{UPSTREAM_RULE_PATH}",
        f"https://cdn.jsdelivr.net/gh/{UPSTREAM_REPO}@{commit}/{UPSTREAM_RULE_PATH}",
    ]
    text = None
    for url in sources:
        log(f"下载 {url}")
        try:
            text = fetch(url)
            break
        except DataError as error:
            log(str(error))
    if text is None:
        raise DataError("所有下载源均失败")

    first_line = text.splitlines()[0].strip() if text.strip() else ""
    if first_line != f"# NAME: {UPSTREAM_NAME}":
        raise DataError(f"上游内容异常，首行不是 '# NAME: {UPSTREAM_NAME}'：{first_line!r}")

    data = parse_rules(text, "upstream")
    check_upstream(data, data["updated"])

    domains = set(data["domains"])
    suffixes = set(data["suffixes"])
    keywords = set(data["keywords"])
    networks = set(data["networks"])

    custom_sha = None
    if os.path.exists(CUSTOM_RULE_PATH):
        with open(CUSTOM_RULE_PATH, encoding="utf-8") as handle:
            custom_text = handle.read()
        custom = parse_rules(custom_text, "custom", allow_keyword=False)
        domains |= custom["domains"]
        suffixes |= custom["suffixes"]
        networks |= custom["networks"]
        custom_sha = sha256(custom_text)
        log(
            f"合并补充清单：域名 {len(custom['domains']) + len(custom['suffixes'])} 条，"
            f"IP {len(custom['networks'])} 条"
        )

    baseline = read_existing_baseline()

    domains, suffixes = dedupe_domains(domains, suffixes)
    networks = dedupe_networks(networks)

    check_regression(baseline, domains, suffixes, keywords, networks, args.force)

    updated = data["updated"] or "unknown"
    files = {
        OUT_DOMAIN_YAML: render_domain_yaml(commit, updated, suffixes, domains),
        OUT_IP_YAML: render_ip_yaml(commit, updated, networks),
        OUT_DOMAIN_LIST: render_domain_list(commit, updated, suffixes, domains, keywords),
        OUT_IP_LIST: render_ip_list(commit, updated, networks),
    }

    meta = {
        "upstream": UPSTREAM_REPO,
        "commit": commit,
        "updated": updated,
        "counts": {
            "domain_suffix": len(suffixes),
            "domain": len(domains),
            "domain_keyword": len(keywords),
            "ip": len(networks),
        },
        "sha256": {path: sha256(content) for path, content in files.items()},
    }
    if custom_sha:
        meta["custom_sha256"] = custom_sha
    files[OUT_META] = json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    write_all(files)

    log(
        f"完成：domain {len(suffixes) + len(domains)} 条"
        f"（后缀 {len(suffixes)} / 精确 {len(domains)} / 关键词 {len(keywords)}），"
        f"IP {len(networks)} 条"
    )
    if keywords:
        log(f"注意：{len(keywords)} 条 DOMAIN-KEYWORD 只写入 domain.list，domain.yaml 无法表达")


if __name__ == "__main__":
    try:
        main()
    except DataError as error:
        log(f"错误：{error}")
        sys.exit(1)
