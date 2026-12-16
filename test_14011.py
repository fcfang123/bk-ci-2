#!/usr/bin/env python3
"""#14011 模板更新接口验证（网关 / 容器内直连）

模仿 devops skill 的鉴权方式：Taihu 令牌走 Authorization: Bearer，
其它令牌走 X-Bkapi-Authorization。

网关侧的观测点说明：apigw 只暴露了 template_detail，没有「读生效设置」的资源。
但 template_detail.description 跟随 setting.desc 落库，可作为间接观测：
    老接口只传 Model（desc 传空）后 description 仍为上一步写入的值
    ⇒ 设置被继承，没有被重置成默认 PipelineSetting。
numeric 字段（maxQueueSize 等）只有 direct 模式能直接断言。

用法：
    python3 test_14011.py                        # 灰度网关，bkci-test 项目
    python3 test_14011.py --project bkdevops     # 换项目
    python3 test_14011.py --no-tag               # 不打灰度 tag（正式网关）
    python3 test_14011.py --stage test           # 测试环境网关
    python3 test_14011.py --direct               # 容器内直连，可验数值字段

退出码：0 全通过；7 有失败
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

DEV_SKILL_SCRIPTS = "/Users/greysonfang/IdeaProjects/skills/devops/scripts"
PASS = 0
FAIL = 0


def chk(name: str, actual, expected) -> None:
    global PASS, FAIL
    if str(actual) == str(expected):
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} :: expect={expected!r} actual={actual!r}")


def skip(name: str, why: str) -> None:
    print(f"  [SKIP] {name}（{why}）")


def stage(msg: str) -> None:
    print(f"\n== {msg}")


class Client:
    """统一客户端：gateway 走 apigw，direct 走容器内 /api。"""

    def __init__(self, project: str, stage_name: str, tag: str, direct: bool):
        self.project = project
        self.direct = direct
        if direct:
            base = "http://localhost:80/api"
            self.tpl = f"{base}/user/templates/projects/{project}/templates"
            self.v2 = f"{base}/user/pipeline/template/v2/{project}"
            self.headers = {
                "Content-Type": "application/json",
                "X-DEVOPS-UID": os.environ.get("BK_CI_USER", "greysonfang"),
            }
        else:
            base = f"https://devops.apigw.o.woa.com/{stage_name}/v4/apigw-user/projects/{project}/templates"
            self.tpl = base
            self.v2 = ""
            sys.path.insert(0, DEV_SKILL_SCRIPTS)
            from auth import build_auth_headers, get_access_token  # noqa: PLC0415

            self.headers = {"Content-Type": "application/json"}
            if tag:
                self.headers["X-GATEWAY-TAG"] = tag
            self.headers.update(build_auth_headers(get_access_token()))

    def call(self, method: str, url: str, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, headers=self.headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(raw)
            except Exception:  # noqa: BLE001
                return exc.code, {"raw": raw[:300]}
        except Exception as exc:  # noqa: BLE001
            return -1, {"error": str(exc)}

    # ---- 便捷方法 ----
    def create(self, body):
        return self.call("POST", self.tpl, body)

    def update_legacy(self, tid, version_name, model):
        if self.direct:
            return self.call("PUT", f"{self.tpl}/{tid}?versionName={version_name}", model)
        return self.call("PUT", f"{self.tpl}?templateId={tid}&versionName={version_name}", model)

    def update_with_setting(self, tid, version_name, model, setting):
        if self.direct:
            url = f"{self.tpl}/{tid}/with_setting?versionName={version_name}"
        else:
            url = f"{self.tpl}/with_setting?templateId={tid}&versionName={version_name}"
        return self.call("PUT", url, {"template": model, "setting": setting})

    def update_setting_only(self, tid, version_name, setting):
        if self.direct:
            url = f"{self.tpl}/{tid}/setting?versionName={version_name}"
        else:
            url = f"{self.tpl}/setting?templateId={tid}&versionName={version_name}"
        return self.call("PUT", url, setting)

    def detail(self, tid):
        return self.call("GET", f"{self.tpl}/template_detail?templateId={tid}")

    def delete(self, tid):
        if self.direct:
            return self.call("DELETE", f"{self.tpl}/{tid}")
        return self.call("DELETE", f"{self.tpl}?templateId={tid}")

    def read_setting(self, tid):
        """direct 模式读 V2 生效设置；gateway 模式读不到返回 None。"""
        if not self.direct or not self.v2:
            return None
        code, resp = self.call("GET", f"{self.v2}/{tid}/latest/details/")
        if code != 200 or resp.get("status") != 0:
            return None
        return (resp.get("data") or {}).get("setting")


TRIG = {
    "@type": "trigger", "id": "0", "name": "trigger",
    "elements": [{"@type": "manualTrigger", "id": "T-1-1-1", "name": "manual",
                  "version": "1.*", "classType": "manualTrigger",
                  "atomCode": "manualTrigger", "taskAtom": ""}],
    "params": [], "containerId": "0", "classType": "trigger",
}
JOB = {
    "@type": "normal", "id": "1", "name": "job1",
    "elements": [{"@type": "executeScript", "id": "e-1-1-1", "name": "s",
                  "version": "1.*", "classType": "executeScript",
                  "atomCode": "executeScript", "taskAtom": "",
                  "scriptType": "SHELL", "script": "echo e2e"}],
    "containerId": "1", "classType": "normal",
}
DESC_A = "e2e-14011-a"
DESC_C = "e2e-14011-c"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", default="bkci-test")
    parser.add_argument("--stage", default="prod", choices=["prod", "test"])
    parser.add_argument("--tag", default="rbac-gray", help="网关灰度标签，空串表示不带")
    parser.add_argument("--no-tag", action="store_true")
    parser.add_argument("--direct", action="store_true", help="在 process 容器内直连")
    parser.add_argument("--keep", action="store_true", help="保留临时模板不删除（便于人工到 UI 查看）")
    args = parser.parse_args()

    tag = "" if args.no_tag else args.tag
    client = Client(args.project, args.stage, tag, args.direct)
    mode = "direct" if args.direct else f"gateway(stage={args.stage}, tag={tag or '-'})"
    print(f"模式={mode} 项目={args.project}")

    stage("0. 创建临时模板")
    name = f"e2e14011-{time.strftime('%H%M%S')}"
    model = {
        "name": name, "desc": "", "labels": [], "instanceFromTemplate": False,
        "stages": [
            {"id": "stage-1", "name": "stage-1", "containers": [TRIG]},
            {"id": "stage-2", "name": "stage-2", "containers": [JOB]},
        ],
    }
    code, resp = client.create(model)
    tid = (resp.get("data") or {}).get("id") or (resp.get("data") or {}).get("templateId")
    print(f"  http={code} templateId={tid}")
    if not tid:
        print("  建模板失败，终止：" + json.dumps(resp, ensure_ascii=False)[:300])
        return 1
    chk("创建模板 status=0", resp.get("status"), 0)

    try:
        code, det = client.detail(tid)
        tpl_model = (det.get("data") or {}).get("template") or {}
        print(f"  model_stages={len(tpl_model.get('stages') or [])}")

        base_setting = {
            "pipelineName": name,
            "desc": DESC_A,
            "labels": [],
            "maxQueueSize": 77,
            "waitQueueTimeMinute": 33,
            "failIfVariableInvalid": True,
            "buildNumRule": "e2e-$BUILD_ID",
            "runLockType": "SINGLE_LOCK",
            "buildCancelPolicy": "EXECUTE_PERMISSION",
            "pipelineAsCodeSettings": None,
        }

        # ---------- 1. /with_setting ----------
        stage("1. PUT /templates/with_setting （新接口：编排+设置）")
        body_model = dict(tpl_model)
        body_model["desc"] = ""      # 编排 desc 留空，让 setting.desc 成为唯一来源
        code, resp = client.update_with_setting(tid, "gray-a", body_model, base_setting)
        print(f"  http={code} body={json.dumps(resp, ensure_ascii=False)[:200]}")
        if resp.get("code") == 1640401:
            print("  ★ 接口还没发布到该网关，后续断言跳过")
            return 7
        chk("with_setting status=0", resp.get("status"), 0)

        _, det = client.detail(tid)
        desc1 = (det.get("data") or {}).get("description")
        print(f"  description={desc1!r}")
        direct_setting = client.read_setting(tid)
        if direct_setting is None:
            chk("设置已写入（desc 落库）", desc1, DESC_A)
            skip("maxQueueSize=77 等数值断言", "网关无读设置接口，需 --direct")
        else:
            chk("写入 maxQueueSize=77", direct_setting.get("maxQueueSize"), 77)
            chk("写入 waitQueueTimeMinute=33", direct_setting.get("waitQueueTimeMinute"), 33)
            chk("写入 failIfVariableInvalid=true",
                str(direct_setting.get("failIfVariableInvalid")).lower(), "true")
            chk("写入 buildNumRule", direct_setting.get("buildNumRule"), "e2e-$BUILD_ID")

        # ---------- 2. 老接口回归（本次修复重点） ----------
        stage("2. PUT /templates （老接口，只传 Model）—— 本次修复重点")
        _, det = client.detail(tid)
        legacy_model = (det.get("data") or {}).get("template") or {}
        legacy_model["desc"] = ""    # 保持空，看 setting.desc 是否被继承
        code, resp = client.update_legacy(tid, "gray-b", legacy_model)
        print(f"  http={code} body={json.dumps(resp, ensure_ascii=False)[:200]}")
        chk("老接口 status=0", resp.get("status"), 0)

        _, det = client.detail(tid)
        desc2 = (det.get("data") or {}).get("description")
        print(f"  description={desc2!r}")
        chk("设置被继承，desc 未被重置", desc2, DESC_A)
        direct_setting = client.read_setting(tid)
        if direct_setting is None:
            skip("maxQueueSize 未被重置", "网关无读设置接口，需 --direct")
        else:
            chk("未被重置 maxQueueSize", direct_setting.get("maxQueueSize"), 77)
            chk("未被重置 waitQueueTimeMinute", direct_setting.get("waitQueueTimeMinute"), 33)
            chk("未被重置 failIfVariableInvalid",
                str(direct_setting.get("failIfVariableInvalid")).lower(), "true")
            chk("未被重置 buildNumRule", direct_setting.get("buildNumRule"), "e2e-$BUILD_ID")

        # ---------- 3. /setting ----------
        stage("3. PUT /templates/setting （新接口：只改设置）")
        only = dict(base_setting)
        only["desc"] = DESC_C
        only["maxQueueSize"] = 55
        code, resp = client.update_setting_only(tid, "gray-c", only)
        print(f"  http={code} body={json.dumps(resp, ensure_ascii=False)[:200]}")
        chk("setting status=0", resp.get("status"), 0)

        _, det = client.detail(tid)
        desc3 = (det.get("data") or {}).get("description")
        print(f"  description={desc3!r}")
        chk("只改设置后 desc 已更新", desc3, DESC_C)
        direct_setting = client.read_setting(tid)
        if direct_setting is None:
            skip("只改 maxQueueSize=55", "网关无读设置接口，需 --direct")
        else:
            chk("只改了 maxQueueSize=55", direct_setting.get("maxQueueSize"), 55)
            chk("其余字段保留 waitQueueTimeMinute",
                direct_setting.get("waitQueueTimeMinute"), 33)
            chk("其余字段保留 buildNumRule",
                direct_setting.get("buildNumRule"), "e2e-$BUILD_ID")

        # ---------- 4. 版本递增 ----------
        stage("4. 校验三个版本都已生成")
        _, det = client.detail(tid)
        versions = [v.get("versionName") for v in ((det.get("data") or {}).get("versions") or [])]
        print(f"  versions={versions}")
        for vn in ("gray-a", "gray-b", "gray-c"):
            chk(f"存在版本 {vn}", vn in versions, True)
    finally:
        if args.keep:
            stage("5. 保留临时模板（--keep）")
            print(f"  模板名={name}")
            print(f"  templateId={tid}")
            print(f"  项目={args.project}")
        else:
            stage("5. 删除临时模板")
            code, resp = client.delete(tid)
            print(f"  http={code} body={json.dumps(resp, ensure_ascii=False)[:200]}")

    print(f"\n==================== PASS={PASS} FAIL={FAIL} ====================")
    return 7 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
