# Sova CI 실패 진단

`contract-foundation`, `security-consumer`가 실패하면 별도 [PipeLens 실행](https://github.com/sangmu1126/sova/actions/workflows/pipelens.yml)의 Summary에 실패한 Job 링크, 유형과 다음 확인 사항을 남긴다. 원래 워크플로의 성공/실패는 바뀌지 않는다.

과거 실패를 다시 확인하려면 Actions → PipeLens → Run workflow에서 main과 실패한 실행의 숫자 ID를 선택한다. 예시로 `49657110078`은 pytest KeyError, `49490172631`은 콘솔 Prettier 실패다. 재실행된 경우 최신 시도 기준이며, GitHub에서 로그를 지웠거나 개별 Job 로그가 8 MiB를 넘으면 진단을 생략한다.

## 범위

- 고정된 [PipeLens 커밋](https://github.com/sangmu1126/PipeLens/tree/3392a2ce4afb5f1ef38720c8267da289f6b2d5d6)의 전처리·분류·규칙 진단을 사용한다. Sova의 pytest 키 누락, Docker Hub 403, 콘솔 포맷 검사에는 추가 안내를 표시한다.
- GitHub Actions 기본 토큰에 Actions와 Contents 읽기 권한만 사용한다. 실패한 PR의 코드나 아티팩트를 실행하지 않는다. 분석 결과에 로그 원문을 복사하지 않는다.
- GitHub App 설치, PR 코멘트, 별도 서버, 외부 AI 호출은 사용하지 않는다. 두 CI가 모두 성공하면 진단 Job은 건너뛴다.
