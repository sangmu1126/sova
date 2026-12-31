"""Read failed jobs as data. Never execute the source revision or print raw logs."""

import asyncio
import os
import re
from pathlib import Path

import httpx

from pipelens.classifier import classify_log
from pipelens.diagnosis import build_rule_based_diagnosis
from pipelens.github import GitHubClient
from pipelens.models import ErrorCategory
from pipelens.preprocessing import preprocess_log

WORKFLOWS = {
    ".github/workflows/contract-foundation.yml",
    ".github/workflows/security-consumer.yml",
}
LIMIT = 8 * 1024 * 1024
LOCATION = re.compile(
    r"(?m)^((?:tests|src|infra|console)/[\w./-]{1,160}:\d{1,8}): (\w{1,48}Error)\b"
)
PRETTIER = re.compile(r"(?m)^\[warn\] (src/[\w./-]{1,160}\.(?:tsx?|css|json))$")


def diagnose(log: str) -> list[str]:
    context = preprocess_log(
        log, chunk_chars=200_000, context_lines=8, max_error_chunks=10
    ).context
    result = classify_log(context)
    diagnosis = build_rule_based_diagnosis(result)
    location = LOCATION.search(context)
    category = result.category
    summary = diagnosis.summary
    action = diagnosis.suggestions[0].description
    # A pytest failure with a missing mapping key is not necessarily a missing env var.
    if (
        category == ErrorCategory.UNKNOWN
        and location
        and location[2] == "KeyError"
        and re.search(r"(?m)^E\s+KeyError:", context)
    ):
        category = ErrorCategory.TEST
        summary = "pytest 실행 중 딕셔너리 키 조회가 실패했습니다."
        action = "해당 위치의 필수 키와 테스트 입력 데이터의 필드를 비교하세요."
    elif (
        category == ErrorCategory.DEPLOY_AUTH and "auth.docker.io/token: 403" in context
    ):
        summary = "컨테이너 초기화 중 Docker Hub 토큰 요청이 HTTP 403으로 거부됐습니다."
        action = "이미지 pull 권한과 레지스트리 접근 정책을 확인하세요."
    lines = [f"**{category.value}** — {summary}", action]
    if category == ErrorCategory.LINT and "Prettier" in result.first_error:
        lines.append("콘솔에서 Prettier 형식 검사를 다시 실행하세요.")
        for path in PRETTIER.findall(context)[:5]:
            lines.append(f"확인할 파일: <code>console/{path}</code>")
    elif location and category == ErrorCategory.TEST:
        lines.append(f"오류 위치: <code>{location[1]}</code> ({location[2]})")
    return lines


async def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    run_id = os.environ["RUN_ID"]
    if not re.fullmatch(r"[1-9][0-9]{0,18}", run_id):
        raise ValueError("Invalid workflow run ID")
    token = os.environ["GH_TOKEN"]
    github = GitHubClient(None, None, LIMIT)
    base = f"https://api.github.com/repos/{repo}/actions"
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token}"}, follow_redirects=True, timeout=45
    ) as client:
        response = await client.get(f"{base}/runs/{run_id}")
        response.raise_for_status()
        run = response.json()
        if run["path"] not in WORKFLOWS or run["conclusion"] != "failure":
            raise ValueError("Expected a failed Sova contract or security workflow")
        jobs = await github.failed_jobs(repo, int(run_id), token)
        if not jobs:
            raise RuntimeError("No failed jobs available for this run")
        summary = [f"## PipeLens · [Run {run_id}]({run['html_url']})"]
        for job in jobs:
            summary.append(
                f"### [Job {job.job_id}](https://github.com/{repo}/actions/runs/{run_id}/job/{job.job_id})"
            )
            data = bytearray()
            async with client.stream("GET", f"{base}/jobs/{job.job_id}/logs") as logs:
                if logs.status_code in {404, 410}:
                    summary.append(
                        "실패 로그를 조회할 수 없습니다. 로그 보존 기간을 확인하세요."
                    )
                    continue
                if logs.is_error:
                    raise RuntimeError(
                        f"Job log download failed (HTTP {logs.status_code})"
                    )
                async for chunk in logs.aiter_bytes(65536):
                    data.extend(chunk)
                    if len(data) > LIMIT:
                        break
            if len(data) > LIMIT:
                summary.append("로그가 8 MiB를 초과해 진단을 생략했습니다.")
                continue
            summary.extend(diagnose(data.decode("utf-8", errors="replace")))
    summary.append(
        "PipeLens 규칙 기반 진단입니다. 원본 로그는 위 Job 링크에서 확인하세요."
    )
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as output:
        output.write("\n\n".join(summary) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
