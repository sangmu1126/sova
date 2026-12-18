# Sova 여섯 테마 재검증과 운영 인수

2026년 12월 16일부터 개인 Sova `main`에서 고정 커밋을 사용해 여섯 테마를 다시 검증했다. 운영 인수에는 한 고객의 계약·업무·데이터·실행에 연결된 증거가 필요하다. [12월 15일 인수 기록](six-theme-acceptance-2026-12-15.md)

| 테마 | 확인한 범위 | 운영에서 확인할 사항 |
| --- | --- | --- |
| 무중단 이전 | EC2↔GCE 양방향에서 브라우저 승인, 온라인 복제와 안정화를 검증했다. AWS→GCE→AWS와 AWS→독립 Linux VM→AWS에서 목적지 신규 주문이 복귀한 AWS에 보존됐다. 3,600건 부하에서 한 번은 62.5ms 최초 전송 기준을 지켜 서명 `PASS`를 받았다. 최근 Debian VM 네 실행에서도 각각 주문 3,600건을 확정했다. WAL 페이지 크기별 첫 전송 기한 초과 건수는 실행 순서를 바꾸자 우열이 뒤집혔고, 네 실행의 서명은 모두 `FAIL`이다. 최신 AWS→GCP 재시험은 접수 정지 시작 후 5,070ms에 `SAFE_HOLD`를 기록했고 목적지 쓰기는 열리지 않았다. [양방향 실행 기록](aws-gcp-direct-qualification.md#aws에서-gcp로-옮기는-동안-주문과-승인-확인) · [실행 순서를 바꾼 반복](#12월-18일--wal-비교-실행-순서를-바꾼-재시험) | 고객 진입점에서 62.5ms 부하·재접속·쓰기 정지·오류율·복구 시간을 반복 측정하고, 최신 서명 경로를 실제 AWS↔GCP 부하에 연결한다. |
| 보안·거버넌스 | 두 브라우저 실행의 실제 AWS·GCP 관리 이벤트를 같은 실행에 묶고, 재전송 중복과 다른 고객의 조회를 차단했다. 별도 TLS 시험에서 보안 보류·신뢰 회수와 실행 직전 재평가를 확인했다. [격리·감사 근거](../design/security-governance.md) | 고객 승인자·실행자·수집기·검증자의 권한 분리와 감사 수집 범위·장기 보존을 확인한다. |
| 목적지 기능 재현 | 전용 HTTPS 보존 저장소를 재시작한 뒤 30,000건 중 지정 시점의 주문 20,000건을 복구했다. 상담 첨부파일 암호화와 WebSocket 재접속, 동기 DB 장애 뒤 승인된 주문 32건 보존도 확인했다. Azure Blob과 Key Vault는 통제된 응답을 실제 로컬 TLS에서 검증했다. [보존 백업 복구의 등록 범위](../restore-snapshot-consistency.md#승인-실행의-백업-복구-증거) | 고객의 저장소·키·업무량으로 복구와 원본 종속성 제거를 검증한다. Azure 실제 제공자 인수는 남아 있다. |
| AI 리소스·데이터 위치 | 발신을 제한한 실제 로컬 Qwen의 최신 분류 지침이 한국어·영어·일본어 합성 문항 네 묶음에서 117/117개를 맞혔다. 네 묶음 각각의 이전 실행에 서명된 `PASS`가 기록됐다. [다국어 실제 모델 실행](#12월-18일--현재-요청을-기준으로-분류한-실제-모델-시험) | 고객 모델의 처리·전송·보존 위치와 업무별 품질·지연을 확인한다. |
| AI 에이전트·샌드박스 | 로컬 모델의 주문 앱 패치 선택, 실제 Harbor 분리 리허설, 별도 승인 후 실제 Pod 교체를 확인했다. 더 최신의 검사가 `UNKNOWN`이면 이전 `PASS`에 의한 새 제출을 거부했다. AMD64·ARM64의 주문 앱·PostgreSQL·HAProxy 이미지 여섯 개를 재검사했다. [Harbor 후보와 실행 이미지 대조](../design/sandbox.md#이전-계획에-등록한-harbor-후보와-실행-이미지-대조) | 고객 앱에서 리허설과 별도 승인, 목적지 실행 이미지의 일치를 같은 계획으로 확인한다. |
| 비용·횡단 관측 | 실제 mTLS 지표를 이전 조건으로 평가했고 DB 인증·첨부 저장소 장애의 경보 재전달과 해제를 확인했다. 수신기를 재시작하지 않고 Collector 토큰과 워크로드 등록의 회수·복구를 검증했다. 동일 AWS·GCP 실행의 공개 단가 추정값을 인증 콘솔에서 읽었다. AWS 비용 할당 태그와 GCP의 청구 내보내기 자료를 확인하지 못해 실제 청구액은 미확인이다. [관측과 청구 확인](../design/observability-cost.md) · [Collector 등록 회수 검증](../evidence/collector-ingress-registration-reload-20261218.json) | 같은 고객·앱·기간의 실제 청구, 온프렘 전력, 외부 경보 전달·보존을 대조한다. |

## 공급자 비밀의 회전과 목적지 객체 교체 확인

`77e86a4`의 전용 kind와 실제 개인 AWS Secrets Manager·GCP Secret Manager를 사용했다. 합성 비밀의 이전, 회전 뒤 재복사, 별도 비밀 접근 거부를 포함해 7개를 통과했다. AWS에서는 조회 도중 비밀의 값은 유지한 채 버전을 교체했다. 이전 대조는 `UNKNOWN`으로 바뀌었고 두 번째 정상 대조에서 일치했다. 같은 이름으로 만든 새 Kubernetes Secret에 기존 UID를 사용한 쓰기는 거부됐다. 합성 비밀의 값은 판정 근거에 포함되지 않았다. 전용 kind와 로컬 kubeconfig를 삭제했고 실행 라벨을 사용해 AWS·GCP의 활성 시험 비밀이 0개임을 확인했다. `owned-provider-secret-handoff/results.xml`의 SHA-256은 `29f23973376aa9f768c6f8d34844e708ac42357e9bf0ef1886d3886003b5eae7`다.

`ef02ee7`의 별도 실제 시험에서는 양쪽 서울 저장 정책을 대조하고 앱용 단기 AWS·GCP 자격으로 현재 값, 회전 결과, 다른 비밀과 이전 버전의 접근 거부를 확인했다. 두 공급자의 검사 8개를 통과했고 보존된 비밀·서비스 계정 시험 자원은 없었다. 컴퓨팅 자원을 만들지 않았다. [비밀 위치와 단기 권한 검증 기록](destination-capability-parity-2026-12-04.md#2026-12-16-서울-저장-위치-재검증)

## 실제 복구와 승인 API 제출

고정본 `4616e0d`의 시험에서 업무 행 2건을 복구하고 목표 시점 이후의 1건을 제외했다. 제어 서버는 감사 조회자의 제출을 거부했고 검증자 제출을 `201`로 받았다. 동일 보고서 재제출의 응답을 대조했다. 보존본 복구를 시작한 시점부터 검증을 마치기까지의 상한은 6,233ms이며, 요구 원본 시점과 복구 시점의 차이 상한은 3ms다. 로컬 저장소 컨테이너와 볼륨, 시험 DB 정리를 확인했다.

원문은 `local-dev-records/sova-dec16.2lR2SZ`에 있다. `recovery-profile-capture/results/run.json`과 `recovery-profile-admission/run.json`의 SHA-256은 각각 `93adf816a9097ec69d2f8d3bca6e75cff513da788db38e5483e77045ddc4c414`와 `219f3858e219357a89800dcd8c84be7ca3f684bc808762a37204262c3f640446`다. `4616e0d`를 사용한 별도 이전 프로그램 시험 9개의 실행 보고서 지문은 `abafec066f776308bb7cf80161c80224e92561bc00b3d556409280fe7f2f6981`다.

## 브라우저에서 이전과 복귀 재검증

`8c70360`에서 Chromium, Keycloak, HAProxy와 TLS PostgreSQL 세 프로세스를 연결했다. 이전 완료, 근거 불명확 시 정지, 출발지 복귀를 각각 확인했다. `6dc0725`에서는 패치한 ARM64 주문 앱과 Linux VM의 PostgreSQL을 사용해 이전 완료와 출발지 복귀를 다시 확인했다. 다섯 실행 모두 고정 소스를 사용했고 시험 DB를 정리했다. Linux VM 실행에 사용한 로컬 컨테이너와 이미지는 시험 뒤 회수했다.

각 원문 경로는 `local-dev-records/sova-dec16.2lR2SZ`를 기준으로 한다.

`6dc0725`에서 같은 실행의 승인과 활성화, 증거 누락 차단, Azure Blob 대조 및 관측 제출을 다시 시험했다. 실제 로컬 TLS PostgreSQL을 사용한 시험 9개가 통과했다. DB 정리를 확인했다. `current-native-program/run.json`의 SHA-256은 `c4b8bf68ca2ff2689c0acb54f5726a42adc1df9e3bd0cbf116ec2bdc35dcbb30`다.

| 소스 | 브라우저 흐름 | 원문 | SHA-256 |
| --- | --- | --- | --- |
| `8c70360` | 이전 완료 | `latest-browser-built/browser-complete/run.json` | `1f042c10abea51607187125e59f609425c3c8ecf0e5ebcb0e9658f3ca668747d` |
| `8c70360` | 근거 불명확 시 정지 | `latest-browser-built/browser-unknown/run.json` | `34c3bb6ed08aefb79b1a7006235c59f9ed4c7f47e11c6f7a7759a266be65d0e2` |
| `8c70360` | 출발지 복귀 | `latest-browser-built/browser-failback/run.json` | `ac79dbd6130c2e75696a5ca1c53b1992b01ca5c984601d58e4583f398f4e84eb` |
| `6dc0725` | Linux VM 이전 완료 | `patched-linux-browser/browser-complete/run.json` | `39567bd0f38dfbbe7cceb6e4102e82a76de3a6737f46ca2df4f30174dab950ea` |
| `6dc0725` | Linux VM 출발지 복귀 | `patched-linux-browser/browser-failback/run.json` | `36d89e5e1ae13f3d17768554e289ae1bff2c2b21e9365a43874cbc48890c6327` |

## 주문 이미지 재검사

2026년 12월 15일 19:06:38 UTC에 갱신된 Trivy DB로 이전 후보를 다시 검사했다. 후보의 Alpine Kerberos 라이브러리에서 심각도 `UNKNOWN` 7건을 발견해 그 실행을 클러스터 생성 전에 중단했다. `6dc0725`에서 `krb5-libs`를 `1.22.4-r0`으로 고정해 ARM64 이미지를 새로 만들었다. 같은 DB로 검사한 Alpine 패키지와 Python 패키지에서 발견 건수는 0이었다. 설치 패키지와 실행 사용자 `10001:10001`도 확인했다. [Alpine ARM64 패키지 이력](https://pkgs.alpinelinux.org/package/v3.24/main/aarch64/krb5-libs)

빌드에 따른 OCI manifest는 `sha256:abe961ba5d2bfb8f65a762d58785b6c3b04b81a7ed4423835d8802dc47dca8ad`다. `kerberos-order-image/image.json`과 `kerberos-order-image/scan.json`의 SHA-256은 각각 `32c372ffecd546f26bc7f73a8e8ccb86547e072aec50fdeb0487c96a0fd0ccc6`와 `c3a52820643e3ec55d88e7c557c7f7822564a7a0934c9615a81d0fb8c0f29047`다.

로컬 Qwen 모델은 위 스캔의 패키지 보완을 리허설 후보로 선택했다. 실제 Harbor 0.26.0을 사용해 네트워크가 차단된 편집 환경과 별도 검증기에서 시험했다. 헬퍼·실행기·검증기의 실제 레이어와 각각의 최신 검사 기록을 대조했다. 검증 점수는 1.0이며 오류 없이 종료했다. 내보낸 Dockerfile의 SHA-256 `68a1d384621807e49e54428acba3108db069e2932718350930c1b3df9c1ec6e3`은 `6dc0725`에 들어 있는 파일과 일치했다. 이 리허설은 배포 권한을 발급하지 않았다.

`harbor-fresh-rehearsal/result-check.json`의 SHA-256은 `bb6e89d3d94bfce04ea518a86e9cc2a76260581f7a05843a0e2a1d004e12f13d`다. 실제 Harbor 시도와 모델 선택의 SHA-256은 각각 `3b14daca364ef4fca2be6ac94e0532daa16727e5d9dc16b54649c9741ee20b4c`와 `0b9285a13708c6da5f1add2db118d26afc4d971a9b4bc7dcb70f1c859b4b5981`다.

## 실제 Pod의 패치와 이전 계획 증거

첫 기준 이미지에서 미분류 7건이 확인된 실행은 중단했다. 이후 공식 저장소에서 받을 수 있는 패키지를 사용해 로컬 시험 기준 이미지를 따로 만들었다. 새 기준 이미지는 HIGH 6건·MEDIUM 6건·LOW 1건·UNKNOWN 0건, 후보 이미지는 전체 0건이었다. 두 이미지는 같은 주문 앱 코드로 빌드했다. 새 기준을 사용한 로컬 모델의 선택과 실제 Harbor 독립 검증을 다시 실행했다.

전용 kind에서 주문 API를 실행했다. 승인 전 교체를 거부했고, 승인 뒤 Pod가 검증한 후보 manifest로 기동한 것을 독립 수집했다. 실제 상태 응답과 기존·신규 주문, 작업, 영수증 각 2건을 점검했다. 신규 주문의 같은 멱등 키는 동일 결과를 돌려줬다. 배포 후 재검사에서 발견 0건이었고 취약한 이전 이미지로의 복귀를 거부했다. 수집한 Pod 관측을 같은 이전 계획의 시작 근거로 제출했다. 최신 검사 상태가 `UNKNOWN`으로 바뀌자 기존 성공 근거 표시와 새 제출을 차단했다.

Kubernetes API는 로컬 루프백에서만 받았고 전용 노드에 Pod의 클러스터 외부 발신을 거부하는 규칙을 적용했다. 전용 kind 노드와 TLS PostgreSQL을 회수했다. `6dc0725`에서 검증 시험 1건을 통과했다. `harbor-verified-rollout/qualification/run.json`과 `harbor-verified-rollout/qualification/scanner-backed-kind-remediation.json`의 SHA-256은 각각 `91d5aa331d07c3884016b9a6998da8fd395e5d6e30c40629287295416e0f02ab`와 `f25b88104d98f26404473172bd3a3fd8f7da39d1a95a27c898c77413c62aea34`다.

## 전체 로컬 회귀

`ab8e1fa`에서 복구 단위 시험 두 파일의 이름을 통합 시험과 구분해 기본 pytest 명령의 모듈 수집 오류를 해결했다. 루프백 접속을 허용한 로컬 기본 모음에서 3,099개 통과와 1,235개 제외를 확인했다. 전용 실환경 설정을 필요로 하는 검사는 해당 하네스의 별도 결과를 사용한다. Starlette의 테스트 전송 라이브러리 이전 관련 경고 1건이 남았다. `whole-suite-local-network.log`의 SHA-256은 `3a564ee87fc5bfef53f73658d3153eaf7745e32cd68e0c9bef4df297f4905921`다.

## 비용 추정과 사설 증거 제출

`d095cd1`에서 실제 TLS PostgreSQL과 검증용 HTTPS API에 합성 비용 추정의 서명 근거를 제출했다. 같은 파일을 재제출하면 같은 영수증이 돌아왔다. 다른 파일·통화·업무·기간·목적지 자원과 보안 보류 해제 전에 본 근거는 거부했다. 이전 프로그램 시험 10개와 콘솔 시험 175개가 통과했다. 별도 실제 mTLS Prometheus의 시험 2개에서 기존 지표 제출과 새 공통 제출을 대조했다. 감사 역할만 가진 사용자의 제출은 거부됐다. 전용 DB와 수집기를 정리했다.

`cost-exact-program/run.json`, 비용 증거 시험 기록, `generic-delivery-telemetry/run.json`의 SHA-256은 각각 `d157a0a8a8836d418ab2c09bf6819f589cdaff2e71ecb63b2ddc6b9e6b57d507`, `090b86538e64003779338b6b2ded66222cf2ff17d82391030179ee2ab1117463`, `2c10f52ca5fc0a5caf3b665ebf5899b5fcfb45e0fe404a1723e81ac81816e93e`다.

## PostgreSQL 이미지의 재검사

개인 AWS 시험의 앞선 준비에서는 기존 PostgreSQL 이미지의 Kerberos 라이브러리 미분류 7건이 발견됐다. AWS 자원을 만들기 전에 중단했다. `5c39999`에서 패치한 PostgreSQL 17.12 ARM64 이미지는 같은 검사 DB에서 발견 0건이었다. 전용 로컬 환경에서 비루트 이미지의 PostgreSQL 실행을 확인했다. manifest는 `sha256:8ebcd8786866d23f6d20e654efe3fcfb6d5d0d28367a85f37b391dac1ea3ecd0`이며, 빌드와 검사 요약의 SHA-256은 각각 `b7d7ed9e877e206cbc30730cfeffdec78104dfed93a3297cc9065ba27e400bab`와 `598afe5baafecca515c4013edd6f2a995d868032ac8fb209878bdafd03037a1a`다.

## 이전 계획에 연결한 감사 연속성

`d33ac89`의 시험은 전용 TLS PostgreSQL의 같은 시험용 원장에서 기준본과 후속본을 별도로 캡처했다. 적재한 기록 2건을 대조했고, 복구 검증 API에서 재사용한 스냅샷·다른 실행·기록 누락을 거부했다. 서명 검증 결과에 감사 원문과 계정명을 공개하지 않았다. 실제 암호화·복호화와 읽기 권한 경계를 포함해 시험 3개가 통과했다. 별도 콘솔 시험 176개를 통과했다. `audit-exact/run.json`의 SHA-256은 `3d6f84060f987e7ae4fbb413fa37bd28397e2ea42b200330fae492e023f2ab2d`다. [이전 계획의 감사 기록 대조](../design/security-governance.md#이전-계획에서-목적지-감사-기록-대조)

`822ede1`에서 암호화된 백업을 보존한 전용 TLS 객체 저장소를 재시작하고, 원본 DB와 로컬 백업 입력을 제거한 뒤 별도 PostgreSQL을 복원했다. 읽기 전용 상태로 멈춘 복원 DB에서 지정된 감사 기록 2건의 일치를 확인했다. 범위 밖 테넌트와 복구 시점 뒤 기록은 포함되지 않았고 복구 검증 계정은 원장 직접 조회가 거부됐다. 실제 복원 DB의 비교 결과는 검증 시험 기록으로 보존했다. 해당 결과를 별도 고객 환경의 제공자 감사 기록으로 간주하지 않는다. 시험 전용 DB·객체 저장소·볼륨을 정리했다. `audit-restored-exact-private/results/run.json`의 SHA-256은 `aa4ffd4f3fe4e919c15ba857df6c03b66997b3566593294cd8ed2b0d02a9f44b`다.

## 개인 AWS EC2와 Linux VM 사이의 이전 및 복귀

`5c39999`에서 개인 AWS의 전용 AMD64 EC2와 로컬 Linux ARM64 VM에서 각각 주문 앱과 독립 TLS PostgreSQL을 실행했다. 실제 Chromium·Keycloak·HAProxy를 통해 출발지 승인, 목적지 전환, 신규 주문, 별도 승인에 따른 출발지 복귀를 검증했다. 논리 주문 4건을 모두 확정했고 결과가 불명확한 쓰기는 0건이었다. 5번의 제출 중 HTTP 오류 응답이 1건 있었고 전송 오류는 0건이었다. 데이터 무결성은 `SATISFIED`, 업무 연속성은 `NOT_QUALIFIED`로 기록했다. 이 시나리오에서 전체 안정화 조건을 검증하거나 운영 자격을 발급하지 않았다.

실행기가 생성한 전용 EC2와 부속 자원의 정리, 로컬 임시 액세스 키 부재, 시험 DB 파일 제거를 확인했다. `aws-current-patched-qualification` 아래 `browser-failback/run.json`, `browser-failback/workspace-user-journey-failback.json`, `aws-source-failback/result.json`의 SHA-256은 각각 `9eadc30f152fa0b11b2b7d4915cdcb2f1bbc44a8e977cff20ae4b47255cb3b1b`, `50bd420ff81686a09e6925010f8448890120ddbdc28030b410cfbe420005b055`, `948bf13da22feb31014d9098e899276741ee6754dff47c115bca2aa33075f5a2`다.

이 실행에서는 EC2를 시작한 뒤 연결 엔드포인트가 준비될 때까지 기다렸다. 다음 실행부터 `5d9c925`의 준비 단계에서 전용 엔드포인트의 소유 계정·네트워크·보안 그룹·상태가 모두 맞아야 EC2를 시작한다. 준비 지연 중 과금되는 컴퓨팅을 먼저 시작하는 구간을 줄이기 위한 변경이다. 단위 시험 9개로 확인했다. [EC2 Instance Connect 엔드포인트 준비 상태](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/create-ec2-instance-connect-endpoints.html)

## 중간에 끊긴 관측의 이전 근거 발행 차단

`822ede1`에서 1초 간격으로 수집하는 실제 mTLS Prometheus와 TLS PostgreSQL을 사용했다. 허용 간격 2,100ms인 관측 구간에서 목적지 카운터와 경보 평가 표본을 잠시 누락시킨 뒤 수집을 복구했다. 마지막 표본은 정상이고 활성 경보는 없었지만 두 표본의 최대 간격이 기준을 넘어 근거 발행을 거부했다. 실제 수집 시험 2개, Python 단위 시험 36개, 콘솔 시험 176개를 통과했고 전용 DB를 제거했다. `bounded-scrape-window/results/run.json`의 SHA-256은 `909a81535ebbd61c4a36cd5c9f8bc57920f82a1882911127169d857eeb5b42c7`이다.

## 두 아키텍처에서 주문 앱·PostgreSQL·HAProxy 실행

이전 빌드는 AMD64를 요청해도 ARM64 기반 이미지를 사용해 OCI 설정의 아키텍처와 실제 실행 파일이 달라질 수 있었다. `f2f1617`은 두 아키텍처를 포함하는 공식 이미지 인덱스를 고정하고 빌드 중 패키지 아키텍처를 대조한다. 의도적으로 ARM64 기반을 지정한 AMD64 빌드에서 거부를 확인했다. [Docker 빌드 검사](https://docs.docker.com/build/checks/)

같은 Apple Silicon 호스트에서 새 이미지 여섯 개를 빌드했다. ARM64는 직접 실행했고 AMD64는 에뮬레이션에서 실행했다. 모든 이미지에서 실제 아키텍처, 비루트 계정과 OCI manifest를 확인했다. 앱은 psycopg 바이너리와 앱 모듈을 불러왔고 PostgreSQL 17.12와 HAProxy 3.4.8은 버전 명령이 성공했다. 고정 Trivy DB에서 여섯 이미지 모두 미분류를 포함한 발견 0건이며 예외는 쓰지 않았다. 이번에 가져온 로컬 이미지 여섯 개를 정리했다.

| 대상 | AMD64 검사 영수증 SHA-256 | ARM64 검사 영수증 SHA-256 |
| --- | --- | --- |
| 주문 앱 | `af33a2cab8f6a79c7ce32e3ccc9f6f20dbbe2f279d9af0aaac0a6ec4ed1d1707` | `059d1d3a27559e5577096461982608a569b5489349dd811815e6fbc6cfc2dcfd` |
| PostgreSQL | `59f1a72ca93129fe48227208517b156b1671c523544b2c3261783c38ccd849c7` | `481adf73c3f0ec7ca48d34677c73cff2b8d0ecf66b91087f2d342133473cbc92` |
| HAProxy | `d8e915283e88f7d81c1d8966a5a0cf9ae18897588459cde67fcfc7ccae4d258b` | `d322af4c95c9fb1d6abd2afe680bf8014734aecaa903665121a14b484cd4cb0d` |

원문은 `canary-image-matrix-requalified`의 환경·이미지별 `scan-summary.json`이다. 이번에 확인한 실행 범위는 바이너리와 패키지의 아키텍처 및 기동이다. 공급자별 연결과 업무 검증은 해당 이전 실행의 기록을 따른다.

## HTTPS 업무 관측의 동시 요청 기준

`ddd686a`의 실제 TLS PostgreSQL·업무 HTTPS·승인 API에서 동시 요청 한도 2건을 등록한 같은 이전 계획을 검증했다. 전환 전후 각각 10건이 예정 구간의 지연과 오류 기준을 충족했고, 관측값은 양쪽 최대 동시 요청 1건이었다. 검증자가 두 원문을 서명해 안정화 판정으로 이어 갔다. 별도 로컬 TLS 측정에서 서버 응답을 늦춰 실제 요청 2건이 겹친 경우를 확인했다. 응답 20건 중 다른 환경·본문 불일치·리다이렉트 3건은 오류로 기록했고 한도를 넘도록 수정한 원문은 거부했다.

이전 프로그램 실제 DB 시험 10개, 독립 TLS 시험 2개, 콘솔 시험 176개가 통과했다. 전용 DB를 제거했다. `parallel-post-change-program/results/run.json`과 같은 폴더의 `independent-program-slo-observation.json`의 SHA-256은 `f67e543ec4e86d9f7ff24bb61dc6f38d3c74ec251f305a8a7b0d68fd05594164`, `d73fd60573aafd09e36a5c060aac6f788d01f1e57360d54c9821f10f80558d5d`다.

## 복제 중 새 주문을 받는 경로

`00b9387`의 로컬 브라우저 시험은 원본에 계속 쓰는 동안 세 주문을 TLS 논리 복제로 목적지에서 읽었다. 이전과 별도 승인 복귀를 마친 뒤 주문 7건을 대조했고 임시 발행·슬롯·구독과 전용 DB를 제거했다. `local-online-cdc-recheck/browser/run.json`의 SHA-256은 `92bf142158367860424d3e940beb3772f76bf62cced3eb84f8d152d12bcb54c6`이다.

같은 흐름을 개인 AWS에서 시작한 `5c569b4`의 첫 시험은 EC2 콘솔의 초기 비ASCII 출력 처리에서 멈췄다. 앱 기동·클라이언트 시험 전에 멈췄으며, 전용 AWS 자원과 로컬 임시 키의 회수를 확인했다. `e99a1b5`는 초기에는 형식이 섞인 출력이 나올 수 있으므로 정확한 실행의 호스트 키와 패키지 준비 표식이 나올 때까지 기다리게 했다. `aws-online-source/aws-source/result.json`의 SHA-256은 `6d4eb1a012d0cc4d340182901e5386c2d1486518d258e93ea60d7bdbeac778e6`이다.

`7c4b89e`의 후속 실행은 개인 AWS EC2의 실제 주문 앱·TLS PostgreSQL에서 독립 로컬 PostgreSQL로 논리 복제를 시작했다. 출발지 쓰기를 닫기 전에 새 주문 3건을 목적지에서 읽었고, 전용 AWS 복제 신원의 다른 업무 범위 접근과 쓰기가 거부됨을 확인했다. 실제 Chromium에서 목적지 전환과 별도 승인에 따른 출발지 복귀를 끝냈다. 주문 7건은 모두 확정됐고 전송 오류와 불명확한 커밋은 0건이었다. 펜싱 중 시험 요청에 HTTP 오류 응답 1건이 있었다. 데이터 무결성은 `SATISFIED`, 업무 연속성은 `NOT_QUALIFIED`이며 전체 운영 자격은 발급하지 않았다. 이 실행의 로컬 DB는 Mac에서 별도 프로세스로 실행했다.

전용 발행·구독·슬롯, AWS 자원, 로컬 임시 키, 시험 DB를 회수했다. `aws-online-source-retry` 아래 `browser/run.json`, `browser/workspace-user-journey-failback.json`, `aws-source/result.json`의 SHA-256은 각각 `2c9ffa3b175a5e68701e3488a2d4e9034e1a1fae4adb8d3d72053ffc07a000e8`, `8f11a4612117ccc31e29b9f8a74434b27fec60a08c9caeda67901a6962e15e97`, `b8a6df617e9f21594316e3e7557922eea623c418eb29fb9637150255999cb643`이다.

## 첫 상태 조회 62ms 지연에서 125ms 주문 시험 반복

첫 상태 조회만 62ms 늦추고 네 Linux 발행기의 주문 도착 간격은 125ms로 유지했다. 두 실행 모두 주문 3,600건을 처음에 접수·확정했고 독립 목적지 DB에서 금액과 영수증이 일치했다. 기능 시험은 실행마다 15개를 통과했고 시험 전용 자원을 회수했다.

| 실행 | 기한 내 첫 전송 | 최장 첫 전송 | 쓰기 정지 상한 |
| --- | ---: | ---: | ---: |
| `separated` | 3,590 / 3,600 | 362.01ms | 587ms |
| `separated-repeat` | 3,591 / 3,600 | 294.92ms | 575ms |

두 실행 모두 전송 시간 기준은 미충족이다. 두 번째 반복에서 늦은 9건은 모두 기존 연결을 사용했다. 타이머 실행이 늦은 요청과 발행 작업을 시작한 뒤 전송이 늦은 요청을 확인했다. 이 반복에서 발행기 CPU 할당량 제한은 기록되지 않았다. 첫 상태 조회 지연이 없는 대조 실행은 앞선 시계 교정에서 불확실성이 30ms를 초과해 실제 부하를 시작하지 않았다. 두 조건 간 개선 여부는 확인하지 못했다.

원문은 `intake-status-pacing-comparison` 아래 각 실행의 `run.json`과 `durable-order-independent-arrivals.json`이다. 실행 SHA-256은 대조·첫 실행·반복 순으로 `293d88260a6dfe7bbfaf9af8cca7b6545af7845ee981b850cc4319463f1d2564`, `db45eb7a8879bee5911025ce466f0e0e55737cac962162d027e06dacc783a591`, `fe29524f693193a22ab607f7812e0fd38ad247bf35cf1d93c079d3ca8db3db47`이다. `7c4b89e`는 같은 30ms 기준 아래 사전에 정한 시간 범위에서 교정 표본을 추가로 받는다. 앞선 세 실행에 이 변경을 소급 적용하지 않는다.

## Key Vault 버전 대조와 로컬 보호 API

`eca8caa`의 전용 TLS PostgreSQL에서 통제된 Key Vault 관측값을 같은 계획의 버전 지문과 대조했다. 계획에 독립 검증 채널을 넣기 전 등록을 거부했다. 다른 실행·버전과 최근 보류 이후에 갱신되지 않은 증거를 거부했고, 검증자가 제출한 서명 파일을 `201`로 받은 뒤 같은 파일에 동일한 영수증을 반환했다. 감사자에게는 확인된 비밀 버전 1개의 건수만 표시했다. Azure API에 실제 요청을 보내거나 자원을 만들지 않았다.

같은 모음의 별도 HTTPS 관측 하나가 등록된 요청 시간 기준을 넘겼다. 프로그램 전체 판정은 11개 중 10개 통과로 미충족이며 시험 DB를 제거했다. `azure-vault-gate-fixed/results/azure-vault-parity-acceptance.json`의 SHA-256은 `3374f379961a165dd16ec75f5547c58034b234150a6f55bca5a3bc33d9abf347`, 전체 실행은 `9c3e32a1e6ecf9e6124268e573d54cb89a018d0a6bddbb766450e6eeb1844ad4`다.

`265db8b`의 별도 반복에서 전용 TLS PostgreSQL과 실제 HTTPS 전후 관측을 포함한 프로그램 시험 11개가 통과했다. Key Vault 대조는 동일한 통제된 제공자 입력을 사용했다. 전용 DB 파일을 회수했다. 실행 SHA-256은 `9f1155958f97f43ee9d2a7dfce1b92f91ee75fd09c23507bacd8700b440d2a3b`이고 원문은 `intake-isolated-clocks/program/run.json`에 있다.

## AWS와 GCP의 DNS 전환 보호 조건

Route 53과 Cloud DNS에서 한 개 IPv4를 가진 단순 A 레코드만 전환 경로로 사용한다. 등록 주소와 공급자가 확인한 응답이 일치해야 변경을 시작한다. 전환 대상 밖 주소, 여러 주소를 반환하는 설정, 가중치·건강 검사 등 별도 정책, 아직 확정되지 않은 이전 변경은 쓰기를 막는다. 변경은 이전 레코드와 일치하는 삭제와 생성의 원자적 묶음으로 제출한다. 이 범위는 DNS 제어와 관측이며 고객 캐시와 HTTPS 요청 성공은 별도 근거가 필요하다. [Route 53 변경 API](https://docs.aws.amazon.com/Route53/latest/APIReference/API_ChangeResourceRecordSets.html) · [Cloud DNS 변경 API](https://cloud.google.com/dns/docs/reference/rest/v1/changes/create)

개인 AWS의 첫 실행은 위임하지 않은 새 존에서 빈 주소를 확인하는 단계에서 멈췄다. `70da252`에서는 시험 존의 응답을 기다린 뒤 실제 전환과 외부 변경의 덮어쓰기 거부 시험 2개를 통과했다. 두 실행 모두 이번 시험 존 0개를 조회로 확인했다. 개인 GCP의 첫 실행은 시험 환경에 Google 인증 라이브러리가 없어 두 건을 건너뛰었다. 초기 요약의 성공 종료 코드는 시험 통과를 뜻하지 않는다. 실행기에서 시험 건수와 제외 상태를 대조하도록 수정했다.

AWS 첫 실행과 재시험의 결과 SHA-256은 각각 `e4de21e1c0160f5cc4a08a00eadba2b2d8c33a9fb787302ec5485da110db77a9`, `81f4ca253c27c95baf751b70b5330790da60bae30b0c5068694c16f2255ff345`다. DNS 조회 비용과 GCP의 존 사용료는 공급자 과금 기준에 따른다. [Route 53 요금](https://aws.amazon.com/route53/pricing/) · [Cloud DNS 요금](https://cloud.google.com/dns/pricing)

`23707cf`의 Route 53 시험과 `84b7e6b`의 Cloud DNS 시험에서 새 존의 권한 응답을 확인한 뒤 각각 두 건을 실제 실행했다. TTL 60초 레코드를 등록 TTL 30초로 오인한 전환은 거부됐고, 원래 TTL로 실행한 전환은 권한 서버에서 새 주소를 응답했다. 두 공급자 모두 외부에서 바꾼 주소를 임의로 덮어쓰지 않았다. 전용 존은 공급자별 조회에서 0개였고 시험의 제외 건수도 0이었다. AWS `dns-live-aws-settled/readback.json`과 GCP `dns-live-gcp-settled/result.json`의 SHA-256은 `61f72d59882760abcf4f662cadb413728ccf65c52c1a227f98bf92a96efed0d0`, `06a911c2ac5f8a102bbab19e8304fe0fc99904ea876fd7d8a0be000623a62d8c`다.

## 한 번의 보존본 복구에서 업무 데이터와 감사 기록 대조

`eeea78e`에서 전용 HTTPS 보존 저장소를 재시작한 뒤 암호화한 백업과 WAL을 사용해 별도 PostgreSQL을 지정 시점으로 복원했다. 업무 행 두 건과 감사 행 두 건을 실제로 읽었다. 다른 범위와 복구 시점 이후의 자료가 비교 결과에 포함되지 않음을 확인했다. 복구 검증자와 감사 검증자가 별도로 서명했고, 같은 계획의 TLS 제어 DB와 보호 API에서 제출·재제출·조회 결과를 대조했다. 감사 역할의 제출은 거부됐으며 두 증거는 실행 권한을 발급하지 않았다.

최초 준비 실행은 계약과 발급자 채널을 함께 등록하지 않아 중단됐고 전용 저장소를 회수했다. 수정 후 실제 실행 결과의 SHA-256은 `8c097276c64b65b9e6b475669b51a3f3e171d91060e360617f2934edec686272`다. `paired-retained-recovery-retry/results/run.json`과 전용 보존 저장소·볼륨의 부재 기록을 보관했다. 제공자 감사 범위는 미확인이다.

## 온라인 복제 순방향 안정화

`b5c5eaa`에서 별도의 로컬 TLS PostgreSQL 세 프로세스와 Chromium·Keycloak·HAProxy를 사용했다. 쓰기 정지 전에 원본에 새로 쓴 주문 3건을 목적지에서 읽었고 전환 후 순방향 안정화 단계까지 완료했다. 업무 주문 6건을 확정했고 데이터 무결성은 `SATISFIED`였다. 펜싱 중 의도한 HTTP 오류 응답 1건이 남았다. 업무 연속성은 `NOT_QUALIFIED`이며 전용 DB와 복제 객체를 회수했다. `local-online-cdc-complete/browser/run.json`의 SHA-256은 `4fbdbd9b6abe342185076ee6951cc4bced27fcd72abb3348a6221ec231c7506e`다.

## 준비된 로컬 vLLM에 실제 요청 전달

`b5c5eaa`에서 발신이 차단된 ARM64 vLLM으로 SmolLM2 모델을 실행했다. 시험 전용 TLS 주소를 사용했고 고정 합성 문장으로 먼저 준비 상태를 확인했다. 이 첫 응답에는 11,110ms가 걸렸다. 준비 이후 Sova가 동일 모델에 실제 추론을 보내 등록 계획에 연결된 영수증을 읽었다. 허용된 실제 요청 카운터는 정확히 1 증가했고 금지 위치는 전달 전 차단했으며 같은 요청의 재제출은 `409`였다. 원장에 프롬프트를 저장하지 않았다. 이 결과는 준비가 끝난 로컬 경로에 해당하며 첫 요청이 10초 안에 응답했다는 근거로 사용하지 않는다.

전용 컨테이너, 루프백 TLS 중계와 시험 DB를 회수했다. `vllm-run/warm-program-latest/qualification/run.json`과 `local-model-dispatch.json`의 SHA-256은 `ce3ce64521fa55e0d3e29d12723628d3c2bf3ed43f8b170a0d892db808d9a4ec`, `a79475b1f0f5816e6e0fb9313966e586e29c52f99bb09a6f075c1e086c3a8511`이다.

`b18a07c` 전체 로컬 회귀에서 3,160개가 통과하고 전용 인프라·자격이 필요한 시험 1,238개가 제외됐다. Starlette 시험 전송 의존성 관련 경고 1건을 확인했다. `full-regression-live-head/pytest.log`의 SHA-256은 `d86ad7fb5e6a4740722be2f7f2067f3423ab610010a6e1bfb7c344a1bd037fc6`이다.

## 같은 125ms 주문 시험에서 발행기 실행 환경 비교

`265db8b`에서 TLS PostgreSQL 세 프로세스, 독립 HTTPS 접수 서버, 발행기 네 개를 각각 준비했다. Mac에서 직접 실행한 발행기와 Linux 컨테이너에서 실행한 발행기로 같은 일정과 기한을 시험했다. 세 실행 모두 주문 3,600건을 첫 시도에 접수하고 한 번씩 확정했다. 목적지의 주문 금액과 영수증 ID도 일치했다. 전용 DB·접수 서버·발행기를 제거했다.

| 발행기 환경 | 기한 안에 전송 | 가장 긴 예약 시각부터 전송 완료까지 | 쓰기 정지 상한 | 실행 보고서 SHA-256 |
| --- | ---: | ---: | ---: | --- |
| Mac 네이티브 | 3,589/3,600 | 281.98ms | 819ms | `1ffcb6f4b59f96a852809e667dbafb1940093e6e44fea1a878044c7ea648d5f1` |
| Linux 컨테이너 첫 실행 | 3,589/3,600 | 418.20ms | 567ms | `6e2b4010933e1b674b3a19055cda2b586d5bb86225d6d6e4e04fdc16cd473b6b` |
| Linux 컨테이너 반복 | 3,584/3,600 | 282.62ms | 722ms | `542890ba0be5c61c68b5287292b59777d1b5a718f396f6ca75f881b82f616a8b` |

Linux 첫 실행의 가장 늦은 요청 하나에서 새 TCP 접속에 307.14ms, TLS 연결에 68.77ms가 걸렸다. 그 실행의 다른 기한 초과 요청에는 새 TCP 접속이 기록되지 않았고 예약 시각보다 늦은 실행이나 전송 지연이 관측됐다. 지연 원인을 한 구간으로 단정할 수 없다. 세 실행 모두 시간 기준을 충족하지 않아 자격은 발급하지 않았다. 실행별 원문은 `intake-isolated-clocks`의 `native`, `linux`, `linux-repeat`에 있다.

`5a838f6`에서 Mac 네이티브 발행기 네 개와 TLS PostgreSQL 세 프로세스로 250ms를 다시 시험했다. 3,600건을 처음에 접수·확정했고 독립 목적지 DB 3,600행의 금액과 영수증이 맞았다. 기한 안에는 3,599건을 보냈다. 가장 늦은 첫 전송은 377.02ms였다. 이 표본에서는 새 TCP나 TLS 연결 없이 타이머 실행까지 178.78ms, 발행 작업 시작 후 전송 처리까지 183.60ms가 걸렸다. 쓰기 정지 관측 상한은 796ms였다. 기능 시험 15개를 통과했고 시험 DB와 프로세스를 회수했다. 전송 기준을 충족하지 않아 이 실행은 자격을 발급하지 않았다. `latency-requalified-native-order/sustained/run.json`의 SHA-256은 `840d64189794174a8aec972e96d8b862ae7a0b562bba9e1ff7230693f7968647`다.

같은 소스로 125ms도 다시 시험했다. 첫 시도 접수·확정·독립 DB의 주문 수는 각각 3,600건이었다. 전송 기한 안에는 3,593건을 보냈으며, 최장 첫 전송은 253.65ms, 쓰기 정지 상한은 808ms였다. 새 접속 없이 늦은 표본에서 예약 작업 기동과 실제 전송 처리 지연을 모두 관측했다. 시간 기준을 충족하지 않아 자격은 발급하지 않았다. 시험 DB와 프로세스를 회수했다. `latency-requalified-native-order/sustained-high/run.json`의 SHA-256은 `0b2c79d84ab54dc6fd0d5e98015b405ae5713b76e52a15eb33c46cd97f0a4196`이다.

## 공급자 진입점의 전후 대조

네이티브 AMD64 EC2에서 `d94b3ad`의 주문 부하를 시작하려던 첫 실행은 Python 3.13의 인증서 검사에서 중단됐다. 시험 CA에 서명 용도가 빠져 첫 주문을 보내기 전 HTTPS 연결에 실패했다. 전용 AWS 자원과 SSH 키, 시험 서버의 DB 파일을 회수했다. `0738c4c`는 새 시험 CA의 서명 용도와 서버·클라이언트의 발급자 식별자를 명시한다. 로컬에서 엄격한 검증을 켠 상호 TLS 핸드셰이크를 통과했고 OpenSSL로 서버·클라이언트 및 두 클라우드의 앱·DB 인증서 6개를 각각 검증했다. `aws-native-intake/result.json`, `strict-x509-fixtures/verified.log`의 SHA-256은 각각 `b54516231a5e216d2c2ec91ce18643df2a662c2a5bb52c3481c93e4058c62db9`, `0b0738a3cba26fdd99e63bdd4ca7e4a5c6951d295855f35f58d89e082e016575`다. [Python 3.13 TLS 검증 기본값](https://docs.python.org/3.13/library/ssl.html#ssl.create_default_context)

AWS ALB는 같은 계정·리전의 대상 그룹과 필터 없는 단일 기본 규칙을 읽는다. HTTP를 확인한 뒤 같은 설정인지 다시 읽고, 규칙이나 공급자 응답이 일치하지 않으면 전환을 확인하지 않는다. AWS의 리스너 변경 인터페이스에는 이전 규칙 버전을 조건으로 전달하는 필드가 없으므로 운영 배치에서 변경 권한을 한 주체로 제한해야 한다. [AWS 리스너 수정](https://docs.aws.amazon.com/elasticloadbalancing/latest/APIReference/API_ModifyListener.html) · [AWS 리스너 규칙 조회](https://docs.aws.amazon.com/elasticloadbalancing/latest/APIReference/API_DescribeRules.html)

GCP URL map은 같은 프로젝트의 등록된 backend와 지문을 HTTP 확인 전후에 대조한다. 주소·경로 규칙, 리다이렉트, 응답 헤더·오류 응답을 가공하는 별도 정책은 지원 범위 밖으로 처리한다. 실제 변경은 직전에 읽은 지문을 사용하므로 중간에 다른 변경이 먼저 적용되면 거부된다. 단위 시험 87개에서 두 공급자의 등록 경계, 구성 변경 중 읽기, DNS 등의 관련 계약을 확인했다. [GCP 지문과 URL map 규칙](https://docs.cloud.google.com/compute/docs/reference/rest/v1/urlMaps)

개인 AWS 서울 리전의 전용 ALB에서 HTTPS로 업무 응답을 읽고 등록한 Lambda 대상 그룹으로 전환했다. 별도 조건부 규칙을 추가하거나 기본 응답을 고정 응답으로 바꾸자 안전한 경로로 확인하지 않았다. 첫 시험 `d1cf7d2`는 이 확인을 통과했으나 로드밸런서 제거 뒤 ACM 사용 표시가 늦게 해제되어 인증서와 보안 그룹을 추가로 정리했다. 원래 시험 식별자와 참조를 대조한 뒤 두 자원이 사라진 것을 확인했다. `owned-load-balancers/aws-cleanup-reconciliation.json`의 SHA-256은 `133de70972bb910c15c68e09322119ad1f884f76b5ec1ddba37de8408b2c044d`다.

`5a838f6` 재시험은 동일한 데이터 경로와 거부 조건을 다시 확인하고, ACM 연결 해제 대기와 개별 자원 정리도 자체적으로 완료했다. 관련 단위 시험은 89개가 통과했다. 종료 후 로드밸런서·대상 그룹·Lambda·보안 그룹·시험 태그 자원은 각각 0개였고 시험 IAM 역할도 사라졌다. `owned-load-balancers-retry/aws.xml`, `aws-cleanup.json`의 SHA-256은 각각 `34b53389daaa1e727ca73aec2578e5752556e782ec6e3d37a2a9307738f199ee`, `fdc6ac74bb3a9169f883d936dd512f46e889fbba6745e38943b5a2f7b82b59c0`이다.

동일한 `5a838f6`의 개인 GCP 시험에서 전용 외부 Application Load Balancer의 HTTP 진입점을 두 Cloud Run 백엔드에 연결했다. Cloud Armor로 등록 시험 주소만 허용했다. URL map 변경 뒤 목적지 고유 응답을 읽었고, 한 번 더 적용해도 상태가 같았다. 먼저 갱신된 지문을 무시하고 변경하려는 요청은 거부됐다. 전용 전달 규칙·프록시·URL map·백엔드·네트워크 엔드포인트 그룹·보안 정책·Cloud Run 서비스를 모두 회수했다. `owned-load-balancers-retry/gcp.xml`, `gcp-cleanup.json`의 SHA-256은 각각 `a68ee92f1eefba022336f5ec00932f369956f88d08d2b1e8929bc7382233cb94`, `17d458da8fa9ea6b80a2f1ba0dc9f8bd7e890ec37a2f1f4715d3845dcebb3c43`다. [GCP 서버리스 진입점 구성](https://docs.cloud.google.com/load-balancing/docs/https/setup-global-ext-https-serverless)

## Linux VM 실행 설정과 운영자 관측 확인

`fe883f6`부터 기존 컨테이너를 사용하려면 등록한 이미지·포트·볼륨뿐 아니라 독립 IPC·cgroup, 추가 장치·권한 금지, 실행할 수 없는 임시 파일 영역까지 일치해야 한다. `8af8a5a`부터 진입 명령, 환경 변수, 작업 위치, 건강 검사 명령을 적재된 이미지와 대조한다. 오버라이드가 있으면 기동이나 준비 확인을 보류한다. 두 고정본의 로컬 Linux ARM64 실행에서 실제 주문 앱, TLS PostgreSQL과 HAProxy로 이전·복귀를 각각 확인했다. 원본과 목적지의 쓰기 권한, 재시작 후 경로와 주문 보존도 검사했다. 매번 전용 컨테이너·설정 볼륨·브리지의 부재를 조회했다.

`bf4e703`은 작업자가 사설 HTTPS를 읽는 동안 운영자 관측이 바뀌거나 철회되면 그 관측을 사용할 수 없게 한다. 파일 권한을 검사한 열린 파일에서만 클라이언트 키를 읽는다. 실제 루프백 mTLS에서 올바른 클라이언트와 TLS 이름을 확인했고, 심볼릭 링크 키·다른 CA·다른 서버 이름을 거부했다. VM 관련 시험 52개가 통과했다. 실행 보고서 `native-vm-isolation-live/results.xml`, `native-vm-process-live/results.xml`의 SHA-256은 각각 `25cf6dee3755316c08cc97e13506d2853332fa4336bc1453fe6d63c9dff13fb9`, `5d18369be902382c267a9e4e2cc88e8fea8b1b13917252a9578cb36347dd5b4f`다.

## 전환 관측 시작 시점의 경보

`924a47d`에서 실제 mTLS Prometheus와 전용 TLS PostgreSQL을 사용했다. 관측 구간이 열릴 때 활성 경보가 있었고 마지막 수집 전에 해제된 경우에는 안전 근거를 발행하지 않았다. 구간 중 수집이 끊기는 경우도 함께 재검증했다. 두 시험이 모두 실행됐고 전용 DB를 제거했다. `telemetry-opening-alert-live/results/run.json`의 SHA-256은 `347db4cf0b4682c3362aca6da8e58b5b5ef42d6996c0f6444457543b9ee678e5`다.

## 전용 AWS EC2와 GCP GCE의 업무 전환과 복귀

`eaacbed`로 개인 AWS EC2를 출발지, 개인 GCP GCE를 목적지로 사용했다. 양쪽 네이티브 AMD64에서 별도 TLS PostgreSQL과 주문 앱을 실행했다. 명령 효과를 독립 조회로 확인한 단계 15개, DB·권한 검사 7개, 실제 HTTP 업무 검사 5개가 통과했다. GCP에서 새로 쓴 주문을 복귀한 AWS 앱과 DB에서 확인했다. 고정 로컬 HTTP 진입점이 각 앱의 TLS 신원을 확인했다. 시험의 쓰기 정지 관측 구간은 순방향 38.84초, 복귀 50.74초였고 업무 연속성 자격은 발급하지 않았다.

양쪽 전용 클라우드 자원과 임시 SSH 키를 제거했다. `current-aws-gcp-round-trip/aws-to-gcp`의 `result.json`, `monitoring.json` SHA-256은 각각 `26121fafd5b57382006670815348ccaba9640d770b15c8ac3d51f9c077d4b6fc`, `aa96f530838c800707748c25cbba7770324e99b18033703a855f96c2418a5130`다.

GCP GCE가 출발지인 별도 실행도 단계 15개, DB·권한 검사 7개, 업무 요청 5개를 통과했다. AWS에서 새로 쓴 주문을 GCP 복귀 후 읽었다. 쓰기 정지 관측 구간은 순방향 11.16초, 복귀 9.51초였다. 전환에 사용한 네트워크와 시간이 이전 실행과 달라 두 결과의 시간 차이를 소스 방향 하나의 영향으로 해석하지 않는다. 양쪽 전용 자원과 키를 제거했다. `current-aws-gcp-round-trip/gcp-to-aws`의 `result.json`, `monitoring.json` SHA-256은 각각 `4d2e0ecce4f5fa9d5f593b1e25c3f800fbf66798c12c9a7b9e353a7cde02b82d`, `17f2043c8511e14701297c108a9bdd4f30d9e81262d716e0ed9ad4403c0bfa70`이다.

6개 테마의 비용 기록에도 같은 두 실행을 연결했다. 현재 AWS 공개 요율을 조회하고 각 시험의 시작부터 정리 완료까지 EC2 `t3.small`, 12GiB `gp3`, 공용 IPv4 한 개를 사용했다고 가정해 AWS 쪽 구성 비용을 추정했다. AWS 출발 시험은 803초에 `USD 0.00725378`, GCP 출발 시험은 670초에 `USD 0.00605234`였다. 이 값은 GCP 사용료·데이터 전송·세금·할인·크레딧을 포함하지 않는다. 실제 청구 금액은 미확인이다. `aws-cross-cloud-rate-estimates`의 두 보고서 SHA-256은 각각 `e3993b53793a92d63b415aab24549b000a93a177ed4860875d8ae2be6b39671f`, `aff6eb611ec547e42fc4459349b07f96b20aebbc1d880dcb6ce912ab20a70e21`이다. [AWS 공개 Price List 안내](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/price-changes.html)

## 인증된 콘솔에서 현재 근거 만료와 이전 기록 보존

`3d15e70`은 최종 영수증 재조회 후 서비스 계약·검증자 신뢰·보안 보류·최신 서명 관측을 하나의 PostgreSQL 스냅샷에서 대조한다. 두 번째 영수증을 읽을 때 새 `FAIL`이 들어오자 통합 API가 이전 `PASS`를 반환하지 않았다. 프로그램 TLS 시험 11개와 Harbor 후보의 최신 근거·회수 관련 시험 12개가 통과했고 두 전용 DB를 회수했다. `program-final-snapshot/results/run.json`, `harbor-evidence-final-snapshot/results/run.json`의 SHA-256은 각각 `998a43ea59fbc5f366c0a12da8b17d5d33cf19c169a368d1b342b4291ba1f33f`, `7ecc70eff0a747ed13fc965e11a112a978d850f20771400b7c517004c4e04396`다.

`4bd055f`의 실제 Chromium·Keycloak·Prometheus·TLS PostgreSQL 시험에서 선택한 계획의 프로그램과 실행 ID를 대조했다. 화면 시험에서 브라우저 벽시계를 고정하고 단조 시계만 진행시키자 현재 근거가 숨겨졌고 이전에 사용한 영수증은 조회할 수 있었다. 인증은 PKCE를 사용했고 응답은 실행 권한을 부여하지 않았다. 두 통합 시험과 콘솔 시험 178개, 빌드·포맷을 통과했다. 시험 DB와 인증 컨테이너를 제거했다. `readiness-clock-browser/results/run.json`의 SHA-256은 `00481915f41e5d0c7550ea1caaf0160883896ab614cb8c1714264d19a6566118`이며 브라우저 보고서의 SHA-256은 `61cbf62b47a6b309f66b0a16c396d67508943c917bcde934deec0c95f51b5119`다.

별도로 `d94b3ad`의 핵심 TLS PostgreSQL 시험 323개가 통과했다. 별도 조건이 필요한 5개는 제외했고 전용 DB를 제거했다. `core-native-current/results/run.json`의 SHA-256은 `98d82c47ebc111fe0c291ef656916c46792725d58be38e566b55c445c106aec4`다.

## 실제 Gateway와 Service의 전환 관측

`4bd055f`의 실제 kind·Envoy에서 HTTPRoute가 등록한 부모·포트를 수락했는지, 대상 응답이 있는지, 관측 전후 동일한 UID와 리소스 버전이 유지됐는지 확인했다. 기존 WebSocket 세션의 동작을 포함해 실제 시험 5개가 통과했다. `e58b6d4`의 별도 kind 시험에서는 등록한 Service와 관리되는 EndpointSlice의 소유 UID, Pod의 UID·주소·준비 상태를 대조했다. 7개가 통과했고 별도 PostgreSQL이 필요한 시험 1개는 업무 시험에서 제외했다. 두 전용 클러스터의 삭제를 확인했다. `gateway-readback-latest/results.xml`, `service-uid-live/results.xml`의 SHA-256은 각각 `df7b8fce3ea5bdaede555a7d12119faca243c6fcec3541795e33579cd4c617b5`, `e9db6faa4a0369e809e859341e45c2a0403478479257f2566d07028125de1b45`다.

## Azure 읽기 전후의 보호 설정 대조

`fcb4973`은 리비전을 읽는 동안 Container Apps의 TLS 클라이언트 인증, IP 제한, 도메인 및 관리 환경이 바뀌면 관측을 거부한다. Azure 공급자 응답을 통제한 단위 시험과 AWS·GCP 경로 어댑터 시험 210개가 통과했다. Azure 계정이나 자원은 사용하지 않았다. `azure-aca-protection-recheck/validated.xml`의 SHA-256은 `854c1724fab33e43b67a4f9fc52fcdffc23d900a3702aa6c1db03288a8d2c21b`다. [Container Apps ingress 계약](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps/get?view=rest-resource-manager-containerapps-2025-07-01)

`f74425e`부터 Blob과 Key Vault에서 등록한 자료를 읽은 후 사설 연결과 공개 접근 설정을 다시 조회한다. Blob 바이트나 Key Vault 값이 일치했더라도 관측 도중 공개 접근이나 보호 설정이 달라지면 해당 증거를 거부한다. 실제 로컬 TLS PostgreSQL과 통제된 Azure 응답을 사용한 프로그램 시험 11개가 통과했고 시험 DB를 제거했다. `azure-protection-program/results/run.json`의 SHA-256은 `80eb7341fd4db9706f004125194974a347ea3b8e030893d9eced8d15fee96c9c`다. [Azure Storage 사설 접속](https://learn.microsoft.com/en-us/troubleshoot/azure/azure-storage/blobs/networking/storage-network-security-faq) · [Azure Key Vault 사설 접속](https://learn.microsoft.com/en-us/azure/key-vault/general/how-to-azure-key-vault-network-security)

`7c39cea`에서는 Azure 모델 응답을 받은 뒤 공개 접근이 열리거나 배포 설정이 달라지면 결과를 반환하지 않았다. 같은 요청 ID를 다시 넣어도 두 번째 공급자 요청은 발생하지 않았다. 합성 Azure 응답을 사용했고 실제 TLS PostgreSQL과 로컬 HTTPS를 포함한 모델 경로 시험 37개가 통과했다. 관리형 모델의 새 호출과 Azure 자원 생성은 없었다. `azure-ai-inference-recheck/results/run.json`의 SHA-256은 `44e883caabc58885a8b2a88985f84881d030dd22ecfb4f19eb72c2edf669363e`다.

## PostgreSQL 대조의 왕복 단축

`cb492b6`은 작은 테이블들의 지문 질의를 한꺼번에 전송한다. 테이블별 행 수, 직렬화, 정렬, SHA-256은 이전과 같다. 물리 크기 또는 직렬화 크기가 서버 계산 한도를 넘는 테이블은 파이프라인을 닫은 뒤 기존 바이너리 COPY로 해시를 계산한다. 실제 TLS PostgreSQL에서 핵심 시험 324개가 통과했고 별도 조건 시험 5개를 제외했다. 없는 테이블은 오류로 처리했고 같은 세션에서 다음 정상 질의를 수행할 수 있었다. [Psycopg 파이프라인](https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html)

같은 TLS DB에서 테이블 3개와 테이블당 20,000행을 준비했다. 매 조건에서 네 번씩 단건과 일괄을 번갈아 실행했고 해시는 모두 같았다. 인위적 지연을 로컬 TCP 중계의 읽기마다 주었고 전체 클라우드 이전 시간을 측정하지 않았다.

| 중계 읽기당 추가 지연 | 단건 중앙값 | 일괄 중앙값 |
| ---: | ---: | ---: |
| 0ms | 97.84ms | 99.44ms |
| 15ms | 662.48ms | 287.94ms |
| 40ms | 1,483.86ms | 561.47ms |

두 시험에서 전용 DB와 파일을 제거했다. `postgres-batched-digest-core/results/run.json`, `postgres-digest-relay-comparison/results/result.json`의 SHA-256은 각각 `43679e296d73bd48ad3a5bed9b0ae93e2025b311bb77f0a45d64f7c18724b50c`, `ff742b980d20493863d38d3790319eb66fd735eb6e43442793b5b134d3ba7128`이다.

## 실제 관측 구간의 비정상 HTTP 응답 차단

`0ff63f1`부터 사전에 `require_success_only`를 등록한 관측 구간은 경보가 없어도 2xx 외의 HTTP 응답이 하나라도 있으면 실행 근거를 발행하지 않는다. 실제 mTLS Prometheus와 TLS PostgreSQL 시험에서 2xx와 401이 함께 집계된 구간은 차단됐고, 2xx만 관측한 다음 구간은 통과했다. Chromium·Keycloak에서 PKCE 인증 후 계획에 결속된 이전 영수증을 확인했고, 현재 관측이 만료되면 현재 상태에서 제거됐다. 두 통합 시험을 통과했고 전용 DB를 회수했다. `telemetry-success-only-live/results/run.json`의 SHA-256은 `1c5b7c1a8568e0397e0f4ac8785806a5e483ec34940e7e01044ddaadb5dab01a`다.

## 개인 AWS EC2에서 GCP GCE로 온라인 복제 후 복귀

`61366c0`에서 AWS EC2의 주문 앱과 TLS PostgreSQL을 GCP GCE로 이전한 뒤 AWS로 복귀했다. 양쪽 DB는 격리된 중계를 통해 피어 이름과 인증서를 검증했다. 두 방향 모두 쓰기를 막기 전에 원본에서 추가한 주문이 목적지에 반영됐고, GCP에서 확정한 주문을 복귀한 AWS 앱과 DB에서 읽었다. 단계 16개, DB·권한 검사 12개, 실제 HTTP 업무 검사 5개를 통과했다. 복제 슬롯·발행·구독을 회수했고 양쪽 시험 자원과 임시 키의 부재를 확인했다.

관측된 쓰기 정지는 전환 13.72초, 복귀 17.76초였다. 업무 연속성 자격은 발급하지 않았다. 서울 리전의 GCP VM·균형 영구 디스크·공용 IPv4 사용료를 관측 구간으로 추정하면 `USD 0.00587679`다. 전송료·할인·세금과 실제 청구액은 이 추정에 포함되지 않는다. `aws-gcp-online-round-trip/aws-to-gcp`의 `result.json`, `monitoring.json` SHA-256은 각각 `edb86df3a01670f660a95c98ae80f89ffb5115274023fa9a45838395bcff0ed0`, `a00f36b1e1cd50ab4c6f041e61ebb3255f006170616dd9ffeb100a45673dec19`다. `online-gcp-compute-estimates/aws-to-gcp.json`의 SHA-256은 `db574df3510fcd42c79ac1cf3e87efeeffa44d88652bbeb3202bee9a133d05c2`다.

## 같은 AI 실행의 품질 증거로 이전 판정

`9c357c70`에서 미리 등록한 합성 업무 시험의 해시·최소 정답 수·최장 응답 시간을 실제 추론 영수증과 대조했다. 콘솔에는 시험 건수·일치 건수·최장 응답 시간만 표시한다. 실제 로컬 Qwen은 6건 중 5건이 일치했고 가장 오래 걸린 요청은 947ms였다. 등록한 합성 시험의 기준을 통과했고 전용 모델 프로세스와 DB를 제거했다. 고객 품질과 데이터 레지던시 자격은 미검증이며 관리형 모델 호출은 없었다.

전용 TLS DB 프로그램 시험 11개도 통과했다. 응답·요청 집합·서명 신뢰가 다르거나 응답 시간 기준을 초과하면 판정에서 증거를 거부했다. 시험 중 서명 신뢰를 철회하자 이미 기록된 단계의 재평가도 차단됐다. `ai-model-quality-same-run-retry/model/qualification/run.json`과 `ai-quality-native-program-retry/results/run.json`의 SHA-256은 각각 `7466c69eae995f91073eddab34c2b2c7f41e79b13718ea97e6a2751c469483bc`, `ac33bb7ae831fd0db4f650163eabbb0b3feaf7cc17d0d55932ebfc1b7129e697`다.

## GCP GCE에서 AWS EC2로 온라인 복제 후 복귀

동일한 `61366c0`의 별도 실행에서 GCP GCE로 시작했다. 전환과 복귀 중 확정된 주문을 상대의 독립 TLS PostgreSQL에서 확인했다. 전환 전후 단계 16개, DB·권한 검사 12개, HTTP 요청 5개를 통과했다. 쓰기 정지는 전환 17.70초, 복귀 13.61초였다. 등록된 두 시험의 임시 DB 복제 객체·클라우드 자원·접근 키를 정리했다. 계약에는 이 시간으로 업무 연속성 자격을 발급하지 않았다. `aws-gcp-online-round-trip/gcp-to-aws`의 `result.json`, `monitoring.json` SHA-256은 각각 `77e3ec19f30939976edc0ae6aa474ccdd89ea89c98e08a6cad32a07a7e81c5d0`, `e300075179cebcdbede664d3b7c89b909a6379e38c0acfb0be4766e503daf353`이다.

| 온라인 복제 실행 | AWS 서울 공개 단가 추정 | GCP 서울 공개 단가 추정 |
| --- | ---: | ---: |
| EC2에서 시작 | USD 0.00667565 | USD 0.00587679 |
| GCE에서 시작 | USD 0.00723570 | USD 0.00636983 |

AWS는 EC2·gp3·IPv4 구성에 시험 시작부터 정리 완료까지를 적용했다. GCP는 해당 실행에서 직접 읽은 VM·디스크·IPv4를 사용했다. 실행별 공개 단가 추정에 데이터 전송·할인·세금과 실제 청구액은 포함되지 않는다. `aws-online-compute-estimates`의 AWS 출발·GCP 출발 파일 SHA-256은 각각 `1be753378832049e3d6b109114688874326f10923a7b3644c4c425efc82bec53`, `8cfa099030954c013bfecd35ac109e3e93f82d03a44c341d0aa4cb09fda34c03`이다. `online-gcp-compute-estimates/gcp-to-aws.json`의 SHA-256은 `3f9a364a176aba52e84e40637ad1f51b2ed1339a362e0c7b1b9af5492ab04bd0`이다. [AWS 공개 단가](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/price-changes.html) · [GCP Compute Engine 단가](https://cloud.google.com/products/compute/pricing)

## 같은 클라우드 시험의 관리 이력을 독립 원장에서 재조회

`6d235e6`부터 EC2와 Compute Engine의 알려진 생성·삭제·시작·정지 작업을 자원 변경으로 기록한다. `6117a85`로 위 두 실행의 등록 VM만 조회해 CloudTrail의 5건과 7건, Google Cloud Admin Activity의 4건씩을 독립 TLS PostgreSQL 원장에 적재했다. 반환된 로그 수에는 재시도나 장기 작업 기록이 포함될 수 있다. 같은 수집을 재실행한 추가 기록은 양쪽 모두 0건이었다. 다른 테넌트·앱 조회와 수집 역할의 원장 직접 조회가 거부됐고, 완전성 기준·계획·승인·실행 효과는 생성되지 않았다. 클라우드 자원은 추가하지 않았으며 전용 DB를 제거했다. 첫 AWS 출발 인수는 시험 환경에서 Google 인증 의존성이 빠져 중단됐고 해당 의존성을 연결한 뒤 반복했다.

`paired-compute-audit`의 AWS 출발 재시험과 GCP 출발 `report.json` SHA-256은 각각 `ed44cc30c4f8342a603f3b167be11e6b1ea9bf266cb60eff4c7d0d83b752eadd`, `1bf82dfd90b2e67ae266e424d2216622afdcecb19fd08b682389aab0ddbd4ca0`이다. 공급자 전체 로그의 완전성 및 고객의 감사 연속성은 미확인이다. [EC2 CloudTrail 이벤트](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/monitor-with-cloudtrail.html) · [Compute Engine 감사 이벤트](https://docs.cloud.google.com/compute/docs/logging/audit-logging)

## 수집 만료와 인증된 콘솔의 표시

`e534650`의 독립 HTTPS 서버 두 곳에서 상태 확인, 일시 장애, 수집기 재시작, 복구, 수집 중단을 재검증했다. 등록한 수집 기한이 일반 표본의 유효기간보다 먼저 끝나면 두 환경 모두 기한에 미확인 상태로 바뀌었다. `periodic-profile-expiry-live/results/scoped-expired.json`의 SHA-256은 `ed057e38dfb4801b3d235e7face316f8657d27f7ef7e9ea3d128d82c864a698e`다.

`6117a85`의 두 통합 시험에서 실제 TLS PostgreSQL·mTLS Prometheus·Keycloak·Chromium으로 전환 영수증과 운영자용 HTTP 지표를 읽었다. 브라우저 벽시계를 고정한 상태에서 서버 관측 시각과 단조 시계로 수치를 만료시켰고, 적용에 사용한 이전 영수증은 조회할 수 있었다. 첫 브라우저 시험은 테스트 도구의 시계 재설정에서 중단됐고, 수정 후 두 시험을 통과했다. 전용 DB와 인증 환경을 회수했다. `operational-clock-browser-retry/results/run.json`, `gate-history-browser/browser.json`의 SHA-256은 각각 `956787caeacdc5f48ca26c7ff532075de66e88265f79c786e7e69effbe971c2e`, `0488eef3e69a1572edbb7a55afcda505f608dc8c4a51769c7d40c67351860cc2`다.

`9c357c70` 전체 로컬 회귀는 3,232개 통과, 별도 인프라·자격 조건 시험 1,240개 제외였다. Starlette 테스트 전송 의존성 경고 1건이 있었다. `full-regression-after-model-quality/pytest.log`의 SHA-256은 `fbd69893716614fd4f7218376dda067764707e71fd9a084723f450a82f6f65d7`다.

## 실제 다국어 모델 응답의 집단별 기준 확인

`dfb79be`의 로컬 Qwen·TLS PostgreSQL에서 영어·한국어·일본어 합성 문장 54건을 등록한 같은 이전 실행에 요청했다. 실제 정답은 영어 17/18, 한국어 15/18, 일본어 15/18이었다. 각 언어의 로그인·결제·기타 분류에서 사전에 정한 최소 정답 4건을 충족했다. 전체 47/54와 최장 1,853ms, 언어와 업무 분류의 12개 기준을 서명해 이전 판정에서 읽었다. 요청 예산을 초과하는 추가 호출은 `422`였다. 외부 모델 호출은 없었고 전용 모델 프로세스와 DB를 정리했다. 실제 고객 품질·가용성·데이터 위치는 별도 인수다. `ai-multilingual-quality-same-run/model/qualification/run.json`, `local-model-classification.json`의 SHA-256은 각각 `e2a6771735b6ff344f26d377e2bb13df07f39729dbe8ab058ba3a3524c9ace1c`, `c2e0251b898e84c063c478f52f76a1d3ca0151b2f9ee2de9fb60f03acccab6f5`다.

## 논리 복제의 구독 및 역할 확인

`0b70904`는 목적지 구독의 원본 접속, 발행·슬롯, 구독 테이블을 하나의 카탈로그 문장에서 읽는다. 출발지 복제 역할의 접속·쓰기 권한도 하나의 문장에서 확인한다. 실제 독립 TLS PostgreSQL 세 곳에서 출발지 발행을 원래 상태로 복원한 뒤에도 목적지 구독에 범위 밖 테이블이 남는 경우를 만들었다. 이때 구독 조회와 자동 해제를 거부했고, 구독 목록을 다시 맞춘 뒤 정상 복제를 완료했다. 원본 DB의 스냅샷 이후 주문이 남았고 복제 객체를 제거했다. `replication-single-snapshot-native/results/run.json`의 SHA-256은 `84773d3e459639389b4587d3da8dc00828d2aa4aa90b5b513b6b7da3c0c25abd`다. 실제 쓰기 정지 시간에 미치는 영향은 별도 반복으로 측정한다.

## 네이티브 EC2 지속 부하의 기준 미달

`0738c4c`를 개인 EC2 `t3.small` Standard와 네이티브 x86_64 Linux, Python 3.13.5, PostgreSQL 17.12로 실행했다. 주문 기능 시험 14개를 통과했다. 125ms 간격의 3,600건 지속 부하에서는 3,448건을 접수했고, 시나리오가 정한 관측 시간 안에 클라이언트가 완료를 확인한 요청은 238건이었다. 독립 DB에 587건이 기록돼 있었다. 계획은 `HANDOFF_COMPLETE`에 도달했지만 부하·영수증 대조·연속성 기준을 충족하지 않아 자격을 발급하지 않았다. 제출 시 대기 시간 초과 538회와 용량 제한 537회가 `503`으로 기록됐다. 위 건수는 재시도를 포함하며, 영구 유실 건수는 이 결과만으로 산정할 수 없다.

동일 인스턴스 CloudWatch에서 5분 CPU 크레딧 잔고는 0.000에서 0.031 사이였다. 09:45 KST 구간의 CPU 사용률 평균은 20.00%로 이 인스턴스의 기준값과 일치했다. 크레딧 한도와 시험 부하 사이의 연관 정황이며 단일 병목 판정은 보류한다. `ffcdf71`의 한정된 비버스트 `c7i.large` 시험 선택지는 동일한 입출력·간격·합격 기준을 비교하기 위한 것이다. 서울 공개 컴퓨팅 단가는 시간당 `USD 0.1008`이며 용량·청구액은 실제 시험 후 확인한다. 기존 전용 EC2와 부속 자원, 시험 서버 DB 파일과 로컬 임시 키는 회수했다. [AWS CPU 크레딧과 기준 사용률](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/burstable-credits-baseline-concepts.html) · [CloudWatch CPU 크레딧](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/burstable-performance-instances-monitoring-cpu-credits.html)

`aws-native-intake-retry`의 `run.json`, `result.json`, `durable-order-independent-arrivals.json` SHA-256은 각각 `8a33bee27017f809dcb190c86e87c5520cf6c7ce3d64ea7c3a0a0f87d9753e94`, `c339303b2efda718970a18cc2acc98c48248f90089f10c0afed4a5c8c7f0b2b9`, `70d192adb1b39631c47b9d6ecd93bc541f12637353db6f2ed92e0768c516e10b`다. `aws-native-cloudwatch-readback`의 `CPUCreditBalance.json`, `CPUUtilization.json` SHA-256은 각각 `2ff5cc499530b9d405d00c84a45bebe6dfdbe8db1dea27d5758eb6dda3e0cca6`, `ba16fff1b946fd6b5f23599d0d0bb82ac09d2513accc68f612d05ec1ea30b713`이다.

## 최근 로컬 지속 부하와 접수 상한 변경

`eac641f5`의 독립 Mac TLS PostgreSQL에서 250ms 간격으로 예약한 3,600건은 모두 전송 기한 내에 발행됐고 접수·완료·영수증이 일치했다. 업무 쓰기 접수 정지의 관측 상한은 550ms였다. 125ms 간격의 별도 실행도 3,600건의 접수와 완료, 독립 DB의 주문 금액·영수증이 모두 맞았다. 최초 전송 7건이 기한을 넘겨 해당 실행은 부하 기준을 통과하지 못했다. 관측 상한은 478ms였다. 두 시험의 전용 DB를 제거했다. `repeat-native-after-replication-catalog`의 `sustained/run.json`과 `sustained-high/run.json` SHA-256은 각각 `79e57132b7f29786732478372c8de50d7f7469f1fb2291a5c80d0d738f8db2f9`, `040050e16edb8502f09d81c1ad669ad988d72bfd8bcccaf469efd9120dd11cd8`다.

`f5b2e43`과 후속 `850782e`는 접수 때마다 주문을 훑어 세던 일을 주문과 같은 트랜잭션의 집계로 바꿨다. 첫 검증에서 권한을 회수한 호출의 거부 사유와 시험 SQL 인자 형식에 문제가 있어 수정했다. 전용 TLS PostgreSQL 재시험 12개를 통과했다. 이전 스키마의 실제 행을 보존한 전환, 동일 주문 재제출, 등록 용량과 4,096건 상한, 한도를 넘는 배치의 전체 롤백, 다른 실행 조회 거부, 트리거 중단 시 접수 거부를 확인했다. `intake-counter-postgres-retry/status/run.json`의 SHA-256은 `b2f00e6f82697141de711043f7e5fa19495fac33e979bb7a700c4e3611ecfada`다. 이 변경이 지속 부하에 미치는 영향은 별도 측정한다.

`7346038` 전체 로컬 회귀는 3,259개 통과, 환경·자격 필요 시험 1,243개 제외였다. Starlette 테스트 전송 의존성 경고 1건이 있었다. 같은 커밋의 GitHub `contract-foundation`과 `security-consumer`가 모두 통과했다. `counted-intake-release-regression/pytest.log`의 SHA-256은 `91b6161bef5dbeb328382acd23b1b6115be523f91bfc55e212b935c6508a2acd`다. [계약 검증 CI](https://github.com/sangmu1126/sova/actions/runs/49690651453) · [보안 소비 CI](https://github.com/sangmu1126/sova/actions/runs/49690651387)

## AWS 출발지와 GCP 목적지의 쓰기 정지 중 주문 접수

`66519a3`에서 개인 AWS EC2의 실제 주문 앱과 TLS PostgreSQL을 GCP GCE로 이전하고 AWS로 복귀했다. 각 방향에서 쓰기를 차단한 동안 별도 TLS PostgreSQL에 주문 1건을 접수했다. 같은 요청을 다시 보내 동일 접수 ID를 받았고, 쓰기 차단 중 집행기는 커밋을 보류했다. 경로를 바꾼 뒤 재기동한 HTTPS 접수기에서 완료 영수증을 조회하고 실제 쓰기 대상 DB에서 주문을 읽었다. 전환 중 접수한 주문은 AWS 복귀 뒤에도 보존됐다. 쓰기 정지 관측 구간은 전환 11.51초, 복귀 16.25초였고 접수부터 완료 확인까지 약 16.31초와 16.22초가 걸렸다.

관측에는 진입점에서 실제 보낸 HTTP 요청을 사용했다. 정해진 두 주문을 확인했으며 지속 부하와 고객 연속성 자격은 발급하지 않았다. 전용 접수 DB와 비밀 파일, 양쪽 클라우드의 시험 자원과 로컬 접근 키를 회수했다. `owned-cross-cloud-intake-verified/aws-to-gcp`의 `result.json`, `monitoring.json` SHA-256은 각각 `5319dc187ef73b12ebc38e671f06ddc6cc0ecd30da3af43a2950b3b6b2448781`, `07d41c4c2ccfe96c943ba5b7f3044d9c30cc5a7573259ad35ebec885ac28c534`다.

동일 소스로 GCP GCE에서 출발한 별도 실행도 완료했다. 순방향과 복귀 모두 쓰기 차단 중 접수에 성공했고 같은 접수 ID를 재조회했다. 경로 전환과 접수 서버 재기동 뒤 영수증·DB 주문이 일치했다. 쓰기 정지 구간은 전환 15.68초, 복귀 11.47초였으며 접수부터 완료 확인까지 15.65초와 14.75초가 걸렸다. 별도 접수 DB·접근 키·클라우드 시험 자원을 회수했다. `owned-cross-cloud-intake-verified/gcp-to-aws`의 `result.json`, `monitoring.json` SHA-256은 각각 `59ca95747868779e7a2751ee70d05b1f762656d9b6b1e456a1e83032693c5477`, `f7f8b2c37e9655ce17ede1106324adbe5995ca4c810d86cb0084a2d0d9ad1550`이다.

## 접수 상한 변경 뒤 Linux 발행기에서 재측정

`7346038`의 독립 Mac TLS PostgreSQL 세 곳과 Linux 발행기 네 곳에서 125ms 간격으로 주문 3,600건을 보냈다. 모두 접수·완료했고 목적지의 금액과 영수증이 일치했다. 최초 전송 3,591건이 기한을 지켰고 최장은 285.59ms였다. 초과한 9건은 기존 연결을 사용했다. 일부는 타이머가 늦게 실행됐고 일부는 발행 후 전송 준비가 늦었다. 쓰기 정지 관측 상한은 953ms였다. 기능 시험 17개는 통과했으며 부하 시간 기준은 미충족이다. 이전 반복과 실행 환경이 달라 개선 효과의 크기는 산정하지 않았다. 전용 DB와 발행기를 회수했다. `counted-intake-release-regression/sustained-high`의 `run.json`, `durable-order-independent-arrivals.json` SHA-256은 각각 `c7719248f4258489f76fe02f0eb333dcae4d89ea18bbf01c3195684e9b0ab98c`, `f843adf3c55cac803bc0c40370eb09c1a6b5fd4edb96f94339a8e49b66`이다.

## 플랫폼 접근 회수 뒤 고객 운영 검증

`da48030`의 전용 로컬 kind·Keycloak·PostgreSQL·S3 호환 저장소를 사용했다. 이전에 보유한 플랫폼의 Kubernetes·DB·인증·객체 저장소 권한을 고객 계정으로 회수했다. 열린 플랫폼 DB 세션의 잔여 수는 0이었다. 고객 계정만으로 새 앱을 배포하고, 회전한 비밀을 새 Pod가 실제 사용함을 Pod 내부의 대조로 확인했다. 이어 새 DB 연결로 주문을 쓰고 백업·복구 및 고객 비밀번호 재설정을 확인했다. 비밀 값이나 전체 환경 변수를 검증 출력으로 받지 않았다.

플랫폼 권한 종료 시험은 `PASS`였고 공급자 종료는 `UNKNOWN`이었다. 실제 고객 클라우드의 자체 운영 자격은 부여하지 않았다. 시험 전용 컨테이너·볼륨과 TLS DB를 회수했다. `platform-exit-private-workload-rotation/qualification`의 `run.json`, `customer-operations-after-platform-exit.json` SHA-256은 각각 `a6137b7f8b5920daf38464fb933fab997030ae79b1efd85785d20223ca06f61d`, `624a3c08c3e461e11dc289b27a5644db73b5a2f030a8ee0aaba26a7837ca02db`다.

## 독립 온프레미스 VM의 사전 인수

`dfa843a`로 이 Mac에 별도 Debian 13 ARM64 VM을 준비했다. 공식 이미지의 SHA-512를 대조했고 호스트 파일이나 SSH 에이전트를 공유하지 않았다. VM에 주문 앱과 TLS PostgreSQL을 기동했다. 인증서 이름을 검증하는 업무·DB 연결과 양쪽 복제에 사용할 루프백 중계를 확인했다. 시험 VM과 전용 접근 키를 제거했고 AWS 자원을 생성하지 않았다. `independent-lima-preflight/results/result.json`의 SHA-256은 `bc570fcea5828b0b08e87b47690043eb7f12ab18170ec7e67508a2adb446d309`다. [Lima의 전용 VM 설정](https://lima-vm.io/docs/config/plain/) · [Lima 포트 전달 제한](https://lima-vm.io/docs/config/port/)

동일 소스의 별도 실환경 시험에서 전용 Linux VM의 준비를 확인한 다음 AWS EC2를 만들었다. EC2의 주문 앱·PostgreSQL을 VM으로 옮긴 뒤 신규 주문을 쓰고 AWS로 복귀했다. 두 방향에서 쓰기를 막기 전에 새 주문 복제를 확인했다. 실행 16단계, DB·권한 검사 12개, 실제 HTTP 업무 검사 5개를 통과했다. 로컬 진입점과 두 독립 TLS DB에서 VM의 주문을 복귀 후 AWS에서 확인했다. 관측된 쓰기 정지 구간은 전환 3.053초, 복귀 1.912초였다. 지속 부하나 실제 고객 진입점의 자격은 발급하지 않았다. 시험용 EC2와 부속 자원, 전용 키, VM을 회수했다. `independent-lima-aws-live/results/result.json`의 SHA-256은 `a3c8eef9e4d8f2e99d6e36ddc3c6a160aeae9ee1cba859e9a410f86a88d97477`이다.

같은 실행의 CloudTrail에서 등록한 EC2의 생성과 종료 상태를 대조했다. 인스턴스 생성 요청에서 종료 확인까지 125초였으며, 부속 자원 정리 확인까지는 147.84초였다. 그 구간과 공개 단가로 `t3.small` Standard, 12GiB `gp3`, 공용 IPv4 한 개의 소계를 `USD 0.00116968`로 추정했다. 전송료·할인·세금·온프레미스 전력·실제 청구액은 포함하지 않았다. `native-lima-vm-audit/aws-resource-cost.json`의 SHA-256은 `826ed2f4aed8f53f03958bef64b96f6a53f994fc939e808ffa2f0369c2fad98f`다.

`850782e`의 별도 AWS→독립 Linux VM→AWS 실행에서 쓰기 정지 동안 양방향 주문을 별도 TLS PostgreSQL에 각각 접수했다. 34.25ms와 41.23ms에 접수했고, 경로가 바뀐 뒤 영수증 확인까지 각각 4.75초와 3.94초가 걸렸다. 정지 관측 구간은 4.30초와 2.67초였다. 실제 쓰기 대상에서 접수 건을 읽었고 전환 중 접수한 주문이 AWS 복귀 뒤에도 남았다. 별도 접수 서버를 재시작하고 영수증을 다시 읽었다. 실제 HTTP 관측에서 `5xx` 응답은 2건, 전송 실패와 미확정은 각각 0건이었다. 시험에 사용한 AWS 자원과 키, 독립 VM, 접수 DB를 회수했다. `independent-lima-aws-durable-retry/results`의 `result.json`, `monitoring.json` SHA-256은 각각 `4996f33d120ceb044c23961e4cd884a8ba226cc5ff7ce3a52a6ba3c30744f307`, `cd9d43452f7a10978a41b5e93433259b6eac2ac8d37468d8d822cf207a29cb2b`다.

## 실제 GCP 글로벌 HTTPS 진입점 전환

첫 HTTPS 시험은 등록한 출발지에서 한 번 응답을 받은 뒤 연속 관측의 기준선이 확정되기 전에 중단됐다. 시험 자원을 회수했다. `eac641f5`에서 출발지 URL 맵 설정과 연속 HTTPS 응답 6개가 일치할 때까지 기다린 뒤 전환했다. TLS 검증에 등록한 CA와 주소를 사용했고 잘못된 CA는 거부됐다. 목적지 응답과 설정이 일치하는 데 226초가 걸렸다. 동일 전환 재호출은 이미 적용된 상태로 확인됐고, 이전 설정 지문으로 쓴 요청은 거부됐다. 이 시험은 HTTPS 진입점을 검증했다. DB와 함께 실행한 고객 업무 전환과 시간 기준은 별도 인수다.

시험의 GCP HTTPS 전달 규칙·프록시·URL 맵·백엔드·Cloud Run·인증서·주소의 이름으로 재조회해 전용 자원 0개를 확인했다. `owned-gcp-https-edge-settled/gcp.xml`, `cleanup.json`의 SHA-256은 각각 `7771e282a18f59604457ce23520467faf56be94ca78c237a5bd30b74d07c371f`, `02de58cd8dd284998f0b402dbdc8db59d895c82a2294a918d2ebcbdfe212cee1`이다.

## 이전 실행의 감사 기록과 공개 요율 대조

`85b58bd`에서 쓰기 정지 중 주문을 받은 두 실행의 실제 AWS CloudTrail과 Google Cloud Audit Logs를 읽었다. AWS 출발 실행은 AWS 6건과 GCP 4건, GCP 출발 실행은 AWS 5건과 GCP 4건을 같은 실행의 환경·자원·시간과 연결했다. 재수집의 추가 행은 양쪽 모두 0건이었다. 대상과 다른 고객 계정, 원장에 직접 접속하는 감사 계정, 올바른 인증서가 없는 연결의 조회를 각각 거부했다. 결재나 계획 상태는 변경되지 않았고, 공급자 전체 감사 범위는 `UNKNOWN`으로 유지했다. 전용 PostgreSQL 파일을 회수했다. `fenced-order-same-run-cloud-audit`의 `aws-to-gcp/report.json`, `gcp-to-aws/report.json` SHA-256은 각각 `b1f2a84685b0728363e62fda81a02081cac7439727e848b7836f0d67ba69e48c`, `d0511d1e1d3b9479d2e892a5ba7f8ec8db06cee058c498c2776df091a0655151`이다.

AWS Price List에서 실제 두 실행 뒤 조회한 공개 요율과 원본 지문을 보존했다. 시험 시작부터 정리까지의 구성 비용은 AWS 출발 780초에 `USD 0.00704602`, GCP 출발 777초에 `USD 0.00701891`로 추정됐다. EC2 `t3.small` Linux Shared, 12GiB `gp3`, 공용 IPv4 한 개의 AWS 구성만 반영했다. 실제 청구와 전송료는 미확인이다. 기존 두 실행에서는 GCE가 기동 중일 때 해당 VM·디스크의 비용 자료를 채집하지 않아 GCP 추정에 연결하지 않았다. `fenced-trial-aws-public-quote`의 두 보고서 SHA-256은 각각 `f7c7b2ad55fd361f6694671281dffc2de6cfaff46d237cee4cfb07ed59bcce44`, `a9fe7347ef6398d9801dcdb7d52dfc2e4cc1c96ec5c0fd7a013d6a1febbc8dd2`이다. [AWS 공개 단가 조회 계약](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_pricing_GetProducts.html)

## 보존 저장소 재시작 뒤 주문 20,000건 지정 시점 복구

`353bc60`으로 실제 TLS PostgreSQL에 각 구간 10,000건씩 총 30,000건을 넣었다. 전용 HTTPS 보존 저장소를 재시작하고 원본을 끈 뒤, 지정 시점의 주문 20,000건을 읽기 전용으로 복구했다. 이후 10,000건이 제외됐고 분리된 두 검증 주체의 서명 결과와 감사 영수증을 프로그램에서 대조했다. 손상된 WAL과 올바른 클라이언트 인증서 없는 백업 요청을 거부했다. PostgreSQL 복구 시작부터 일시정지까지 1.006초가 걸렸다. 실제 고객 데이터와 원격 보관소의 전체 복구 시간은 별도 검증한다. 시험 DB·보관 컨테이너·볼륨을 제거했다. `retained-pitr-volume-confirmed/results`의 `run.json`, `paired-restore-report.json` SHA-256은 각각 `c39c5a488ce1a4f9a2995dc06041f7c17e46d89999f3f10fd9fbf52ecbacf865`, `6fdad19de18dec3d2f7aa6ec4968ec5d66b8ef107087c58206556f69cf3ec332`이다.

`af5c793`은 같은 백업·WAL·복구 지점에서 감사 검증용 사본을 따로 만들었다. 서비스 복구본은 읽기 전용으로 유지했고 그 사본에서만 복구를 완료했다. 새 검증자가 제품의 감사 내보내기 함수로 원장 두 건을 읽어 암호화 보존본과 대조했다. 원본 자격과 인증서, 다른 고객의 내보내기, 원장 직접 조회·삭제는 거부됐다. 서비스 복구본에서 주문·작업·영수증 20,000건을 읽고 이후 주문 10,000건을 배제했다. 두 독립 검증자의 복구·감사 결과를 같은 계획으로 읽었다. 공급자 전체 감사 수집 범위는 `UNKNOWN`이다. 복구 DB·검증 DB·제어 DB와 보존 저장소 컨테이너·볼륨을 회수했다. `sova-recovery-audit-product.Oih4bnMt/results/run.json` SHA-256은 `a8feb53470ae9043ef4e0897255c8b70dba0ebeaedab3822b1abdee7453cf177`이다.

첫 시험에서 관리자와 감사자가 하나의 시험 인증서를 사용해 접속 역할 분리를 입증할 수 없었다. `3dd0f93`에서 두 인증서의 발급자와 주체를 분리하고 PostgreSQL의 로그인 매핑을 고정했다. 원본과 감사 검증용 사본에서 각각 감사자 인증서의 관리자 접속과 관리자 인증서의 감사자 접속이 거부됐다. 원본 감사자 인증서는 복구 사본에서 거부됐다. 재실행에서도 주문 20,000건과 감사 기록 두 건을 같은 계획에서 확인했고 이후 주문 10,000건은 빠졌다. 관련 회귀는 35개 통과·조건부 제외 2개였다. 최초 회귀의 루프백 포트 제한은 로컬 수신을 허용해 재시도했다. 시험 DB와 보존 저장소를 다시 회수했다. `sova-recovery-audit-mtls.RLgZJ3Jy/results/run.json` SHA-256은 `69eac8f6901eaa420354b0dc8c1d5c7c6c6501b17a4b4867206202fd956c4d0d`이다.

## DB 인증과 첨부 저장소 장애의 실제 경보 전달

`e2216b0`의 별도 환경에서 실제 OpenTelemetry Collector, Prometheus, Alertmanager와 전용 HTTPS 수신기를 사용했다. DB 로그인 장애와 첨부 요청 장애에서 수신기가 첫 경보에 `503`을 보냈고, 재전달과 해제 경보는 각각 `204`로 받았다. 두 통합 시험이 통과했다. 전용 수집 네트워크와 컨테이너, DB 파일을 제거했다. `operational-evidence-and-alerts`의 `alerts/run.json`, `alerts/application-alert-delivery/qualification.json`, `alerts/attachment-alert-delivery/qualification.json` SHA-256은 각각 `01fe27e254e5367e50ffc30e71ffc9d93c045eb419c8522165697f72fc32cd85`, `540e033abb358c7f2bff584d343b5ad14ab74fdb2df16cb151f2052cc5fac655`, `dce1b3b58fcfc05cca71641f1fd2e6f10cd4eec1258bb8d286f91195f8ac5b26`이다.

`485e6ac`은 위 두 장애 경로에서 첫 경보 영수증을 SQLite에 커밋하고 실제 수신기를 한 번씩 재시작했다. 각 시험에서 재시작 전 발생 요청 세 회가 `503`을 받았다. 재시작 뒤 같은 발생을 `204`로 처리하면서 영수증은 추가하지 않았으며, 해제는 별도의 `204` 영수증으로 남겼다. 최초 구현에는 SQLite 읽기 전용 URI 지정과 독립 조회기의 생명 주기 문제가 있었다. 다음 시험에서 Alertmanager의 재시도가 수신기 재시작보다 빨라지자 재시작 시각과 영수증 일치를 통과 조건으로 두고, 시험 수신기가 재시작 때까지 `503`을 유지하도록 수정했다. 최종 시험 두 개는 모두 통과했고 관측 컨테이너·네트워크·TLS DB를 회수했다. 고객 온콜 연동과 장기 보존은 별도 인수 대상이다. `sova-alert-restart-verified.6O99IE9M/results`의 `run.json`, `application-alert-delivery/qualification.json`, `attachment-alert-delivery/qualification.json` SHA-256은 각각 `104a328f3da4ccc06ba62274cbc99a8681374d92f4f0d979c0ee21223495e52c`, `1989eee888b24e9487dcf4ddc7de869f71186ecd71c5f0dafcb9e8a29d26cdc5`, `c9a3acd035dfd4fa5aab354cfb1c9ee8bd5fd2b303cbcb659b51e08222233c03`이다.

## 지연 기준만 초과한 실행의 콘솔 표시

`353bc60`에서는 모든 주문이 독립 DB까지 확인되고 등록한 다른 조건을 채웠을 때, DB 대조 건수와 최장 전송 지연을 실패 근거로 표시한다. 실제 TLS PostgreSQL을 사용한 이전 프로그램 시험 11개에서 서명·검증 채널·계획·부하 조건이 일치한 제출만 상세값을 표시했다. 등록 부하가 다른 경우는 실패 상태만 반환했다. 실행 준비 상태와 실행 권한은 실패로 유지했다. 콘솔 시험 182개를 통과했고 시험 DB를 제거했다. `signed-first-upload-readiness/results/run.json` SHA-256은 `b5a9cad3280a9520eaf27f21e18c8a4e2d5197195cf09255147e44b9095e7a75`다.

`ddfa328`에서는 실제 Keycloak PKCE와 Chromium에서 합성 업무의 정상 완료와 서명된 전송 실패를 각각 조회했다. 실패 화면에는 등록 허용값과 실측 최댓값을 표시했다. 정상 완료 문구가 나타나지 않았고 로그아웃 뒤 이전 내역이 화면에서 사라졌다. 두 전용 인증 컨테이너·네트워크·DB를 회수했다. `authenticated-upload-budget/results/run.json` SHA-256은 `004eaa1527528d9d2926d6e2669ab84c694ad8ae8d9282a41e7fda366eeadc0a`다.

`bacef58`은 같은 실행에서 실제 첫 전송 기한을 넘긴 건수를 서명 근거와 콘솔에 추가했다. 이전 버전의 건수 없는 실패 기록도 읽고, 전체 건수보다 큰 지연 건수 및 다른 부하 지문의 상세 표시는 거부했다. 실제 TLS PostgreSQL 시험 11개와 인증 브라우저 시험 2개를 통과했고 시험 자원을 제거했다. `authenticated-upload-late-count`의 `program/run.json`, `browser/run.json`, `browser/first-upload-overage-browser/result.json` SHA-256은 각각 `3c69fd48b150679746cba5d8cd6948a83c88a5d40d9225b7ae2d5064ef1d0c46`, `105bf2cd52fcd10facbecd2c4d5079cccb42805eec9a6e8dc21fd0d991225b11`, `b0bb3930a5123e11095820185121170736fd02accb73adc49632567343a4c791`이다.

## 같은 업무 코드의 비버스트 EC2 지속 부하

앞선 `t3.small` 시험의 업무 코드 `0738c4c`, 보안 소스, 합격 기준과 발행 간격을 유지하고 개인 서울 `c7i.large`에서 실행했다. 125ms 간격 3,600건을 모두 기한 안에 처음 보냈고, 접수·완료·독립 DB 금액·영수증이 모두 일치했다. 최초 전송 지연 최댓값은 8.54ms였고 쓰기 정지 관측 상한은 609ms였다. 기능 시험 15개가 통과했다. 시험을 감독하는 Python 프로세스가 최종 근거 집계에서 로컬 패키지를 읽지 못해 전체 결과는 실패로 남았다. 원문과 종료 코드는 보존했다. 새 감독기가 같은 경로를 검증하는 시험은 별도 실행한다.

같은 EC2의 CloudWatch 5분 버킷 세 곳에서 CPU 사용률 평균은 7.58~24.22%였다. 관측은 해당 크기와 시험 배치의 결과이며 CPU 크레딧만을 원인으로 확정하지 않는다. 전용 EC2 및 부속 자원, 로컬 키, 시험 DB를 제거했다. `aws-native-intake-fixed-cpu/results`의 `run.json`, `result.json`, `durable-order-independent-arrivals.json` SHA-256은 각각 `6d580c104058d4a0840133b4858672e9588635e7bf575c616a0c8e735b4e1246`, `b5aef49cfdfb3019f2b28ae59dee57a56d1f5f6dd1edf9baa755182c8f61cef1`, `8930394aef3ba9824a5c7854845a7987965a70797aea9fd1bf76864590e8c8ab`이다. `fixed-cpu-intake-measured-cloudwatch.json`의 SHA-256은 `0b19608db39c8d90cf0ee4052c9561162bb5930727e08c4c7be66daefe85ded9`다. [EC2 CloudWatch 지표](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/viewing_metrics_with_cloudwatch.html)

`e358aef`에서 검증기와 하위 시험이 같은 고정 소스를 읽도록 바꿨다. 셸의 `PYTHONPATH`를 비운 독립 Mac TLS PostgreSQL에서 250ms 간격 주문 360건의 업무와 최종 근거 검사를 완료했다. 예제 부하 조건을 통과했고 전용 DB를 제거했다. `standalone-native-supervisor/results/run.json` SHA-256은 `1872394fd8f5c1c97d909bdf8ac374839d2dc07ea054d0b52b3c4b9fe69184a6`다.

서울 `c7i.large`에서 수정된 검증기 `35fff7f`로 125ms 시험을 재실행했다. 주문 3,600건이 모두 최초 전송 기준을 충족했고 접수·완료·독립 DB 금액·영수증이 일치했다. 최초 전송 지연 최댓값은 6.12ms, 쓰기 정지 관측 상한은 684ms였다. 실제 PostgreSQL의 독립 접수 게이트웨이와 별도 부하 생성기를 사용했고 시계·근거 대조까지 포함한 시험 17개가 통과했다. 전용 AWS 자원·접속 키·시험 DB를 제거했다. 운영 자격은 발행하지 않았다. `aws-fixed-native-final-report/results`의 `run.json`, `result.json`, `durable-order-independent-arrivals.json` SHA-256은 각각 `607d762c150f952c2cbc7c252109bfd35d95156263c8ae7ff33bae9aac251c1d`, `edb5252edc67049c37cb9b607d213d81d4e242218ba1d2582b0ca1b13cdd77af`, `5166ecd8c1fc3e513bd93a62462ac4324b6ac5ee2196726a34eb7d92bfd63c20`이다.

`bf751e9`의 독립 로컬 TLS PostgreSQL에서 브라우저 승인부터 온라인 복제, 목적지 활성화와 안정화까지 다시 확인했다. 출발지가 쓰기를 받을 때 발생한 주문 세 건이 목적지에서 읽혔고 전용 발행·슬롯·구독을 제거했다. 인증과 시험 DB를 회수했다. `browser-online-cdc-current-local/results/run.json` SHA-256은 `0bcf7be316f69532bb608045aa316cd8e6b982a6c5d371cb5e24638326b876ca`다.

## 실제 모델의 합격과 기준 미달을 같은 계약 구조로 검증

`fb8ae68`에서 발신이 제한된 로컬 Qwen에 한글·영어·일본어 합성 문의를 각각 두 실행으로 평가했다. 양쪽 모두 54건 중 47건이 일치했다. 등록 한도 10,000ms를 사용한 실행은 최장 1,354ms였고 서명 근거가 `PASS`였다. 차단 인수용으로 1ms를 등록한 실행은 최장 1,158ms였고 같은 실행의 실제 검증 영수증을 결속한 `FAIL`을 남겼다. 두 실행이 사용한 모델 프로세스·TLS DB·임시 키를 회수했다. 운영 모델 품질이나 데이터 위치 자격은 부여하지 않았다.

단독 이전 프로그램 시험에서는 실제 TLS PostgreSQL에 정상, 오분류, 응답 지연 세 경우의 독립 검증 기록을 각각 등록했다. 정확한 실패 평가만 제한된 통계를 표시했고 다른 공급자 기록의 제출을 거부했다. 검증자 신뢰를 철회하면 현재 판정이 `UNKNOWN`으로 바뀌었다. 검사 13개가 통과했다. 핵심 TLS 회귀는 324개 통과, 별도 실행 조건이 필요한 6개 제외였다. `final-quality-program-4cf873e/program/run.json`, `local-ai-quality-signed-negative/core/run.json` SHA-256은 각각 `157d2aef2c759316609e38bfdb52bccd06b269c978d54a75435505f5c02e9d02`, `53cf709d31b03a77a30727678875f4d83bb0c9e05b2a40eb2884a48687027761`이다. 정상 모델과 실패 모델의 `qualification/run.json` SHA-256은 각각 `f61d5d6c77fc86047784ad3fb7a826a9d7e74e75fe5d46f0712908ddc55b99ed`, `6fdd443a488cbb33b8fbb0942cd3b695262f380d276d300fc200d2b6e1a86237`이다.

`5032d8c`의 정확도 시험에서는 같은 합성 문의 54건 모두의 일치를 등록 기준으로 사용했다. 외부 접속을 제한한 로컬 Qwen이 47건을 맞혔고 최장 1,603ms는 응답 시간 한도 10,000ms 안이었다. 검증은 같은 실행의 실제 응답 영수증 54건과 대조한 뒤 정확도 미달을 서명된 `FAIL`로 표시했다. 시험 두 개가 통과했고 임시 키·모델 프로세스·TLS DB를 회수했다. `real-model-exact-match-check/model/qualification`의 `run.json`, `local-model-classification.json` SHA-256은 각각 `a3744bb2f7ba1919d3f23c702f09f2d3ac30448c4ddedb1d84299836fd0edde3`, `d2151b2222757b639c9e5acd98eb9d5c813f814649e125a19baba3ccd24c8170`이다.

### 다국어 분류 지침의 후속 검증

동일한 Qwen 가중치와 외부 발신 차단 상태에서 영어·한국어·일본어의 분류 지침을 구체화했다. 문항 묶음마다 전 문항 정답, 언어·분류별 전 문항 정답, 최장 10,000ms를 계약에 등록했다. 먼저 기존 54문항과 지침을 만들 때 사용하지 않은 합성 27문항을 평가했다. 환불 상태 문의에서 남은 오류를 확인한 뒤 결제 정의를 보완하고 기존 두 묶음과 새 합성 18문항을 재평가했다. 기존 문항에서 영문 환불 문의가, 추가 문항에서 일본어 환불 문의가 각각 한 건씩 오분류됐다. 가장 느린 응답은 1,622ms였다. 각 묶음의 실제 응답을 TLS PostgreSQL 영수증 및 같은 계획의 서명 판정에서 대조했고, 요청 한도 초과는 HTTP 422로 거부됐다.

| 소스 | 합성 문항 | 서명 결과 | 시험 실행 SHA-256 |
| --- | ---: | --- | --- |
| `4411b7d` | 기존 53/54 | `FAIL` | `4b354ababaa44899d0cee0a1d8c8a4bdcf811cfc5e1f1e3cc5edc2242056efdd` |
| `4411b7d` | 별도 27/27 | `PASS` | `357928b46b8ac927ff7a6077256c1ed0381194e97bbcf03ac56a2d493975a526` |
| `0dc5f10` | 기존 53/54 | `FAIL` | `03bb896c667814868fb55907dcc0e8b7f54a14eeed795f3722426b90315de1b1` |
| `0dc5f10` | 별도 재실행 27/27 | `PASS` | `6da9fe252c0e84f94a62bbded0c16ac0ca584deac6de2c3f402da32524805324` |
| `0dc5f10` | 새 문항 17/18 | `FAIL` | `3cadf1f45badf7fe96f04681be1e8311a48c5090a64f07b3abe37cbf6fd8b298` |

원문은 `sova-qwen-multilingual-qualification.zmuu5yu2`와 `sova-qwen-payment-status.yvwabkQg`의 각 `qualification` 디렉터리에 있다. 모두 전용 모델 프로세스·TLS DB·키를 회수했다. 실제 고객 입력에 대한 품질과 위치는 미검증이다.

### 12월 18일 · 현재 요청을 기준으로 분류한 실제 모델 시험

로그인·결제·앱 조작이 함께 언급되는 합성 문항 18개를 추가했다. 기존 지침의 `748a90d5`는 일본어 앱 조작 문의 한 건을 잘못 분류해 17/18과 서명 `FAIL`을 기록했다. `799b6c2e`는 이미 해결된 문제를 배경으로 읽고 현재 요청으로 분류하도록 지침을 바꿨다. 문항 원문과 기대값, 전 문항 정답 기준, 언어·분류 그룹 12개의 기준 및 최장 10,000ms는 유지했다.

| 문항 묶음 | 정답 | 최장 응답 | 서명 | 시험 실행 SHA-256 |
| --- | ---: | ---: | --- | --- |
| 기존 | 54/54 | 1,953ms | `PASS` | `ab33f1b0dec64ba9773781f8b7ff92ddc799b0c0d65ed54febfceee3d5604782` |
| 별도 | 27/27 | 1,920ms | `PASS` | `89ef3ff793ef707c63e72471f4f4e85ce6765381c56605faccf7453f39a16560` |
| 추가 | 18/18 | 1,918ms | `PASS` | `acaed53ff71fe58d6f30d94f3126749e63b5719736c4cdac84c5240e623a77d4` |
| 현재 요청이 섞인 문항 | 18/18 | 1,982ms | `PASS` | `535e576d1ead53e2c4294097db302f09ad34e1bb3b32bd0a62d28214dcb5da66` |

모든 실행은 같은 Qwen 배포 지문과 TLS PostgreSQL을 사용했다. 문항 묶음별로 실제 응답 영수증을 대조하고 각 이전 계획에서 판정을 다시 읽었다. 호출 한도 초과는 모두 HTTP 422로 거부됐다. 모델 프로세스의 외부 IPv4·IPv6 연결 차단을 확인했고 임시 DB·모델·접속 자격을 회수했다. 실제 고객 품질과 데이터 위치는 별도 인수다. 원문은 `local-dev-records/sova-qwen-primary-request.h19qohex`에 있다. 기준 실행 보고서의 SHA-256은 `dec91b7ece6b5ff000e53d0fee19ffe350632cce2ae7ddc560e875da32ec16f4`다.

## 같은 AWS·GCP 이전 실행의 자원 구성과 비용 추정

`8df7d64`에서 AWS EC2→GCP GCE→AWS 온라인 복제 중 보호된 접수 경로를 사용했다. 전환과 복귀 중 받은 주문을 경로 변경 뒤 실제 쓰기 DB에서 확인했다. 쓰기 정지 관측은 9.94초와 13.43초였다. 이 실행에 한해 GCE가 기동 중일 때 VM·디스크·공용 IPv4 구성을 조회하고, 애플리케이션 관측과 전용 자원 회수 영수증을 같은 실행으로 연결했다. 각 클라우드 자원·접수 DB·전용 접속 키를 회수했다.

준비부터 정리까지 732초를 기준으로 AWS 구성 비용은 `USD 0.00661241`, 실제 조회한 GCP 구성의 추정 비용은 `USD 0.00582113`이었다. 공개 단가로 VM·디스크·공용 IPv4만 계산했다. 실제 청구액과 전송료는 미확인이다. 콘솔 읽기 모델에서 실행 지문과 등록한 앱이 일치할 때 두 금액을 표시했고 다른 고객·미등록 앱 조회에서는 반환하지 않았다. 비용 응답은 실행 권한을 부여하지 않는다. 원문 `paired-measured-cloud-intake/results`의 `result.json`, `monitoring.json`, `gcp-footprint.json` SHA-256은 각각 `054e42f8492898b2fdaf9ef2253fce1b0fe8e7dd3acbdf50ce68b341f7d0c889`, `74518c8dacdc68043cedaa028741d36b7301277e80457f8d5dc66f0a4888eb6c`, `e85090329cf5f1315ed5ff2e8a57074cbc217f434849470337157fb245f3789b`이다. `paired-measured-cloud-estimates/console-read-verification.json` SHA-256은 `5e70541ff90600322b4f32caa4df230f38a2d418c4672fc2ec9d042fa51efea4`다. [비용과 횡단 관측](../design/observability-cost.md)

같은 실행에서 수집한 관리 이벤트는 AWS 5건과 GCP 4건이었다. 실제 TLS 감사 원장에서 실행 시간과 등록 자원을 대조했고 두 수집기의 중복 삽입은 없었다. 감사 전체 범위는 `UNKNOWN`을 유지했다. `paired-measured-cloud-audit/report.json` SHA-256은 `7eb16b6a72b6113b9abefa2b598354f7ccfc79153990acd39910f4d35f06499f`다.

같은 732초 시험의 청구 귀속을 개인 계정에서 다시 조회했다. AWS 비용 할당 태그는 비활성이었고 GCP에 현재 신원이 조회할 수 있는 청구 내보내기 데이터셋이 없었다. 두 공급자의 실제 청구액은 미확인으로 유지했다. `paired-measured-actual-billing-readback.json` SHA-256은 `3c0acb833582ed25d5914747e2a840044eb251a1d654e669f3f3b415021d2554`다.

`6634f57`의 실제 Keycloak·Chromium·TLS PostgreSQL 시험에서는 합성 비용으로 화면 표시를 별도 확인했다. AWS와 GCP의 두 추정값이 같은 실행의 관측과 함께 표시됐고 실제 청구액 미확인 문구와 전용 앱별 청구 자료도 구분해 읽혔다. 시험 2개와 콘솔 회귀 183개가 통과했고 운영 권한은 부여하지 않았다. 전체 기본 회귀는 3,269개 통과, 1,247개 제외였다. 전용 브라우저 인증 환경과 DB를 회수했다. `trial-cost-authenticated-browser/results/run.json`, `release-6634f57d-regression/pytest.log` SHA-256은 각각 `78e16caa8b3d5e5e99eb70d1517afe48d3908519b9a77a4cd5583bef96fa41e5`, `75c47815b5a62a5d21f343238d48f389790bdfae58a48a2c9460e9857dec39ee`다.

## 실제 상담 첨부파일과 PostgreSQL 장애 복구

`b77ef30`에서 Chromium, HAProxy, 실제 HTTPS 객체 저장소와 OpenBao, 독립 TLS PostgreSQL을 연결했다. 출발지 저장소를 사용할 수 없는 상태에서 목적지가 암호화한 첨부파일을 읽었다. 쓰기 정지 직전 파일은 전환에 포함됐고 복귀 후 파일 세 개와 선언한 테이블 일곱 개를 대조했다. 브라우저는 메시지 네 개를 중복 없이 표시했고 전환·복귀에서 재접속을 각각 2,055ms와 2,090ms에 관측했다. 세션 권한을 회수하자 로그인 상태가 정리됐다. 실제 제품 흐름 시험 한 건이 통과했고 TLS DB, 전용 객체 저장소와 볼륨을 제거했다. `production-attachment-and-db-recovery/encrypted-consultation/proof`의 `run.json`과 `encrypted-consultation-transition.json` SHA-256은 각각 `c9455627f3144fc8095f57973385af10e223e5732956956f96e4502e4dc85cba`, `81b3ea1012fd4bfa9abafe3a322c3b766dff178dbe7248c30b62bd0a3fda7b14`다.

같은 고정본의 별도 PostgreSQL 동기 복제 시험에서는 전용 주 서버 장애 후 대기 서버로 복구했다. 성공 응답한 주문 32건을 모두 읽었고 중복 주문과 동시에 쓰기를 받는 서버는 관측되지 않았다. 시험이 기록한 복구 시간은 1.945초였다. 시험 한 건이 통과했다. `production-attachment-and-db-recovery/synchronous-recovery.log` SHA-256은 `11e5db649cf697bdaa0312967b46f30acc266aca6b1976208dc2b6335f671221`이다. 두 로컬 시험의 측정값은 고객의 통합 RTO나 브라우저 무중단 보장에 사용하지 않는다.

## 두 환경에서 같은 125ms 부하의 시간 기준 대조

`35fff7f`를 사용한 서울 EC2와 ARM64 Debian VM에서 같은 부하를 실행했다. 각각 독립 DB에서 주문 3,600건의 금액과 영수증을 확인했다. EC2는 이 실행의 시간 조건을 모두 충족했다. Debian VM은 첫 전송이 125ms를 넘긴 요청 16건이 있어 시간 조건 미충족이다. 지연 16건 중 신규 TCP 연결은 5건에서 관측됐다. 전송 준비·시작·TLS 구간을 분리해 보존했으며 단일 원인은 확정하지 않았다.

| 실행 | 최초 전송 기한 준수 | 최장 최초 전송 지연 | 쓰기 정지 관측 상한 | 시간 조건 |
| --- | ---: | ---: | ---: | --- |
| 서울 EC2 `c7i.large` | 3,600 / 3,600 | 6.12ms | 684ms | 충족 |
| Debian 13 ARM64 전용 VM · 2 vCPU · 2GiB | 3,584 / 3,600 | 557.06ms | 1,306ms | 미충족 |

EC2의 CloudWatch 5분 버킷 세 개에서 CPU 사용률 평균은 13.12~22.71%였다. `fixed-cpu-final-measured-cloudwatch.json` SHA-256은 `1a71aafcbcf45cbc0d8f9887f4ef76f268181ae10eeaa243ed2d0a148263249b`다. Debian VM과 디스크를 제거했다. `standalone-lima-arm64-load-retry`의 `run.json`, `result.json`, `durable-order-independent-arrivals.json` SHA-256은 각각 `241653d070c44cf3a02e7fc7fd9fd467a6333c9172313823a48be82132a0cc18`, `0cf1a950a1c53d0ec9592db43a7d5618bb9175f545eaf7da5a794e9f70b141c3`, `e229be8b3f346bf55d5798f166e452d1c9a28bcb63ad63e651ece3806fb2fedc`다.

`72fedf1`의 비용 산정은 요청한 인스턴스와 실제 조회한 인스턴스 유형을 비교한 뒤 해당 서울 요율을 사용한다. `c7i.large` 실행의 준비부터 정리까지 938초에 `USD 0.02796283`으로 추정됐다. 시간당 `USD 0.1008`의 Linux Shared EC2와 12GiB `gp3`, 공용 IPv4 한 개를 포함한다. 실제 청구 시간·데이터 전송료·할인·세금은 미확인이다. 두 공급자 비용 관련 단위 시험 15개를 통과했다. `c7-qualified-trial-estimate/estimate.json` SHA-256은 `e66beb725cd56921c37df43d2c8505de7d1e37d3ca7fec97ea8c095775811208`이다. [AWS Price List Query API](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_pricing_GetProducts.html)

`c469948`은 Linux 발행기에 속한 CPU 그룹과 발행 스레드의 실행·대기 시간을 남긴다. 같은 코드와 입력률을 이전과 동일한 2 vCPU·2GiB VM에서 다시 실행한 뒤 4 vCPU·4GiB VM으로 비교했다. 2 vCPU는 첫 전송 93건과 최종 확인 65건이 각각의 기준을 넘겼다. 4 vCPU에서는 첫 전송 24건이 기준을 넘겼고 최종 확인 기한 초과는 없었다. 쓰기 정지 상한은 각각 5,021ms와 1,067ms였다. 두 경우 모두 주문 3,600건과 금액·영수증이 일치했다. 스레드별 누적 실행 대기는 각각 35.07~38.37초와 2.11~3.98초였으며 CPU 그룹에 할당량 제한 구간은 기록되지 않았다. 각 VM에서 기능 시험 17개를 통과했지만 125ms 시간 기준은 미충족이었다. VM 두 대와 디스크를 모두 제거했다. `standalone-lima-tuning/{2cpu,4cpu}/run.json` SHA-256은 각각 `8c65c1447e44f74a79f740a42d1bf8755014600f55d0c66d9b2dc7d860c8ec09`, `97ea45a45c13d8762f64a64d71ebfba00b66d34ab4d47e57a2ef73d54ae1bac2`다.

`fc7b3b4`의 4 vCPU VM에서는 주문 서비스·PostgreSQL을 시작한 프로세스 계열과 발행기 네 개의 CPU 배치를 분리했다. 전용 발행 CPU를 시작과 종료에 대조했고 같은 125ms에 첫 전송 기준을 넘긴 주문은 11건이었다. 스레드별 누적 실행 대기는 0.40~0.73초, 최장 첫 전송 지연은 395.90ms, 쓰기 정지 상한은 643ms였다. 최종 확인이 늦은 주문은 없었고 DB 행·주문 금액·영수증 3,600건이 일치했다. 시간 조건 미충족과 VM·디스크 회수를 각각 기록했다. `standalone-lima-isolated-client/results`의 `run.json`, `durable-order-independent-arrivals.json` SHA-256은 각각 `0893b9f196bdfdab02e345ba9e196aaaeb024df84704a400c8c2bd1219595709`, `f2143a37f0ec4b91e1a1beeed3b82ac7b3ab45fd32a603cae1fab7745b12076e`다.

같은 CPU 배치의 별도 250ms 시험은 주문 3,600건 모두를 확정했고 목적지 금액·영수증이 일치했다. 첫 전송 기한을 넘긴 두 건은 기존 연결을 사용했다. 최장 첫 전송 지연은 381.36ms였고 쓰기 정지 상한은 903ms였다. 최종 확인과 쓰기 정지 기준은 충족했고 250ms 전송 기준은 미충족이었다. 기능 시험 17개와 전용 VM·디스크 제거를 확인했다. `standalone-lima-250ms-isolated-client/results`의 `run.json`, `durable-order-independent-arrivals.json` SHA-256은 각각 `7c01267bbc51c83d9cba689f0724335597a9c3d4bd29461c389157fdb17036ca`, `0855b591dbc0e7f0e553201d69677fae8912f4b78d911a8e66f0012f4a5def0d`다.

`fc7b3b4`와 같은 4 vCPU 배치에서 첫 상태 조회만 62ms 늦추고 125ms 주문 간격을 유지했다. 3,595건이 처음부터 전송 기한을 지켰고, 초과한 5건 중 2건에 새 TCP 연결이 있었다. 최장 첫 전송 지연은 276.67ms였다. 주문 3,600건이 접수·확정됐고 목적지의 금액과 영수증이 일치했다. 예약부터 확정까지 p95 1,163.51ms, 최장 2,959.97ms, 쓰기 정지 상한 534ms였다. 기능 시험 17개가 통과했고 전용 DB·VM·디스크를 회수했다. 전송 시간 기준은 미충족이다. `standalone-lima-balanced-polling/results`의 `run.json`, `durable-order-independent-arrivals.json` SHA-256은 각각 `9f0ab2e51fe40ba0454960697a939af099f19d4c260757ad0013ca5e66988985`, `fdf3e03741db11cb57eaf0a5cd62cb7f30ca6c057b57b253c6fe68b30bb91747`다.

같은 호스트·소스·상태 조회 지연으로 전용 Debian ARM64 VM을 6 vCPU로 늘렸다. 5 vCPU에 서비스 프로세스와 PostgreSQL을 배치하고 남은 하나에서 발행기 네 개를 실행했다. 최초 전송 3,600건 모두 125ms 안에 시작했고, 최장 105.75ms였다. 주문 3,600건의 접수·확정과 목적지 DB의 금액·영수증이 일치했다. 예약부터 확정까지 p95 1,125.99ms, 최장 2,143.43ms, 쓰기 정지 상한 491ms였다. 기능 시험 17개가 통과하고 전용 DB·VM·디스크를 회수했다. 이 결과는 해당 시험의 합격이며 운영 자격 발급 기록은 생성하지 않았다. `standalone-lima-paced-followup/results`의 `run.json`, `durable-order-independent-arrivals.json`, `result.json` SHA-256은 각각 `345da6d3b52879f5cecbdaea7207c5ec251039f9ea61d570a6e055bffc14df08`, `f9f3b71ba01ce4b1495eb77c39f4f8675b3f177b2ab2d26c90b1489ade797cfa`, `784a1132fc78d39320cfd680d94438642f8bd5df5a89176d81df37bfe29b1d4a`다.

같은 6 vCPU 배치에서 요청 간격 62.5ms의 1,440건을 짧게 비교했다. 1,437건이 첫 전송 기한을 지켰고 초과한 세 건 모두 기존 연결을 사용했다. 최장 첫 전송 지연은 99.90ms였다. 1,440건 전체의 접수·확정, 목적지 DB의 금액·영수증이 일치했다. 예약부터 확정까지 p95는 1,149.75ms, 쓰기 정지 상한은 461ms였다. 기능 시험 17개를 통과했고 전용 DB·VM·디스크를 회수했다. 62.5ms 전송 기준은 미충족이다. `standalone-lima-paced-double-rate/results`의 `run.json`, `durable-order-independent-arrivals.json`, `result.json` SHA-256은 각각 `a45e8a9af2a3b7c77fd061a4808d3dd60e728eb9125448f0be0aa2279747d9df`, `e0f6ddcc38cfebe6311377734da415e19931535612ca8a0ef2acf21eae00579f`, `acd5ddba7a550ddf8754cdd88c98e0f65e6154fdbe2936562ab6027ac5c1936f`다.

### 발행기 두 CPU의 후속 비교

`b2f8f98`의 6 vCPU VM에서 서비스와 DB에 네 CPU를 두고, 발행기 네 개를 나머지 두 CPU에 두 개씩 고정했다. 62.5ms 첫 실행은 주문 1,440건의 확정·금액·영수증을 대조했고 1,403건이 첫 전송 기한을 지켰다. 호스트가 13:02:51부터 13:19:18 KST까지 절전에 들어간 기록이 있어 이 실행의 지연은 CPU 구성 비교에서 제외했다. DB·VM·디스크를 회수했다. `sova-dec16-continuation.gwu3vplg/results`의 `run.json`, `durable-order-independent-arrivals.json`, `result.json` SHA-256은 각각 `eaefe2cfa3361d54c32521e5ac5ad8aefbeec8d31526a2e850ae77cf9f840f82`, `061f3645fb4a9682988eac3ab962a1c479127d53f5a6f5b1272c55ccb672cfd6`, `9ea36fbcf13ed17076e45e82b9fc74c6067f569a57b560c5ac4c5a4c09845c4e`다.

같은 소스·CPU 배치에서 시험 동안 호스트 절전을 방지하고 재실행했다. 주문 1,440건 모두 62.5ms 첫 전송 기한을 지켰고 최장 첫 전송은 13.27ms였다. 전부 접수·확정했고 목적지 DB의 금액과 영수증이 일치했다. 예약부터 확정까지 p95는 1,114.41ms, 쓰기 정지 상한은 410ms였다. 기능 시험 17개와 부하의 예시 시간·업무 기준을 충족했으며 전용 DB·VM·디스크를 회수했다. 이 결과의 검증 범위는 합성 주문 1,440건의 단일 90초 부하다. `sova-dec16-continuation-awake.mrTGRTkb/results`의 `run.json`, `durable-order-independent-arrivals.json`, `result.json` SHA-256은 각각 `05743c3b86d3a48b7892f08d192f0695c51df648a34db6dc7429829d8d981bcc`, `7d5d8f381d28adbe984cf24dc9ff8f540d7a21c0b2e00c0ea94f9f8d0de10c45`, `00d35312ad978fa0962c7cebfbed6be4f42f43c93486afa9e56eff61c1f9d99b`다.

`3e63161`은 같은 6 vCPU 배치와 첫 상태 조회 지연 62ms를 사용해 62.5ms 간격 주문 3,600건을 225초 동안 보냈다. 3,600건 모두 첫 전송 기한을 지켰고, 최장 첫 전송 지연은 32.35ms였다. 원본 쓰기 정지 중에도 접수했고 목적지 DB에서 3,600건의 확정·금액·영수증이 일치했다. 쓰기 정지 관측 상한은 577ms, 예약부터 확정까지 p95는 1,118.77ms, 최장은 2,291.25ms였다. 기능 시험 17개와 부하 시간·업무 기준을 통과했다. 전용 VM·디스크·DB를 회수했다. 검증 범위는 해당 온프렘 환경의 합성 부하 한 회다. `sova-sustained-62ms.JmTzVSDU/results`의 `run.json`, `durable-order-independent-arrivals.json`, `result.json` SHA-256은 각각 `ef8aa0ecc7e9be3e41756fbed1e22f5448062ab18fed6a2739aa7b9be615eaf0`, `9ca38c401c8c21c8a1d634f041cbb6a4ce55e39ac5a9dae38b0f0bec9ec98884`, `81a68fd1b62c116df3ce0bfca3d43189104e4b1020adf7d488ee6ee3913480ee`다.

## 실제 시험의 비용 추정값을 인증 브라우저에서 대조

`c469948`에서는 실제 측정한 732초 실행의 원본 관측과 양쪽 비용 추정을 각 원본의 지문으로 고정했다. 전용 TLS PostgreSQL과 Keycloak으로 로그인한 Chromium에서 `USD 0.00661241`과 `USD 0.00582113`을 해당 공급자 행에서 각각 확인했다. 실제 청구액 미확인 문구를 함께 읽었고, API는 내부 원문 지문을 반환하지 않았다. 같은 브라우저 검사에 포함된 앱별 청구 자료와 다른 검증 자료는 통제된 시험용 기록이다. 시험 두 개가 통과했고 전용 인증 환경과 DB를 제거했다. `measured-cost-browser-retry/results/run.json`과 `change-history-browser/trial-costs.png` SHA-256은 각각 `4aa16073c8dd937c972e9e677046ea9645535dead99d2555b338684230d8f114`, `39de7aa6dd3315f68a69d3025a4f743f3330968edcb1c1c53f4383877c3a4193`이다.

같은 시험의 기존 AWS·GCP 청구 조회 기록도 `2cd442a`에서 원문 지문과 UTC 기간을 함께 등록해 인증 브라우저에서 읽었다. AWS는 비용 태그 비활성, GCP는 조회 가능한 청구 데이터세트가 없어 두 금액이 모두 미확인으로 표시됐다. 별도의 합성 청구 자료에서는 등록한 AWS 보고 금액과 GCP 잠정 금액을 정확한 소수 문자열로 확인했다. 합성 파일에서 실행·앱·기간을 유지하고 AWS 금액만 바꾼 뒤 새로고침하자 API가 자료를 미확인으로 반환했고, 화면에서 기존 금액과 교체 금액이 모두 사라졌다. 두 브라우저 시험과 관련 단위 시험 142개를 통과했다. 로컬 TLS DB와 인증 컨테이너·네트워크를 회수했다. 실제 청구 조회를 다시 실행하거나 클라우드 자원을 만들지 않았다.

원문은 `sova-pinned-billing-invalidation.MMCWdBwD/results`에 있다. `run.json`, `change-history-browser/result.json`, `first-upload-overage-browser/result.json` SHA-256은 각각 `76f02574c50d4acb51e697354b49403d443e87b654261b818e62b5e37b32bc2b`, `d41ab35bac208b1b602aa52c49f3b0c11210dcee792cde09c542a37514c8596f`, `ddd2ba0b871f9348386d4212d0a0a8faa799878df06a9e84d6e8860cf5301952`다. [청구 등록과 기간](aws-gcp-recurring-operations.md#실행과-설정)

## 온라인 복제 이후 브라우저에서 출발지 복귀

`c469948`의 별도 로컬 브라우저 시험에서는 쓰기를 받는 중 주문 세 개를 목적지에서 먼저 읽었다. 이후 전환과 별도 승인 복귀를 진행해 쓰기 정지 중 접수한 주문을 각 활성 DB에서 확인했다. 전환과 복귀 뒤 HAProxy를 각각 재시작해 같은 HTTPS 주소에서 활성 앱의 응답을 확인했고 복제 객체와 전용 DB를 회수했다. 이 시험의 전환은 안정화 완료 전에 복귀하는 분기를 실행했다. `browser-online-cdc-failback-local/results/run.json` SHA-256은 `d97afedf0c52cd3c77878f25249b22810e9ef37e842afb3f7342e7e85e1bafd8`이다.

`bf751e9`의 실제 AWS EC2→GCE 브라우저 시험은 온라인 복제 중 주문 세 개의 목적지 반영, 사설 TLS 구독, 제한된 AWS 복제 역할, 전환·안정화와 주문 여섯 건의 최종 확정을 확인했다. 독립 경로 확인까지의 쓰기 정지 상한은 30.714초였으며 시험 중간의 확인 대기를 포함한다. HTTP 오류 응답은 한 건, 전송 실패와 미확정 주문은 각각 0건이었다. 시험 자원과 전용 접속 키를 회수했다. [실행별 원문과 지문](aws-gcp-direct-qualification.md#aws에서-gcp로-옮기는-동안-주문과-승인-확인)

`9672798`의 GCE→AWS EC2 브라우저 시험은 AWS의 사설 구독과 GCE 복제 읽기 역할을 검증했다. 전환 전에 복제한 주문 세 개를 목적지에서 읽었고 안정화 뒤 주문 여섯 개를 모두 확정했다. HTTP 오류 응답은 한 건, 전송 실패와 최종 미확정 주문은 각각 0건이었다. 쓰기 정지 상한은 확인 대기 포함 45.597초였고 양쪽 전용 자원·키를 회수했다. [두 방향의 실행별 지문](aws-gcp-direct-qualification.md#aws에서-gcp로-옮기는-동안-주문과-승인-확인)

`4762238`의 별도 AWS EC2→GCE→AWS EC2 시험에서는 전환 전에 주문 세 개를 복제했다. GCE에서 받은 신규 주문은 별도 승인으로 AWS에 복귀한 뒤에도 읽을 수 있었다. 두 쓰기 정지 구간에 `202`로 접수된 주문을 활성 DB에서 각각 확인했다. 브라우저 세션 만료 후 재로그인해 같은 복귀 계획을 다시 열었고, HAProxy 재시작 뒤에도 기존 HTTPS 주소가 AWS로 연결됐다. 총 일곱 건이 확정됐으며 여덟 번의 제출 중 HTTP 오류 응답 한 건, 전송 실패 0건, 최종 미확정 0건이었다. AWS와 GCP의 시험 자원·키 및 전용 DB를 회수했다. [복귀 기록과 실행 지문](aws-gcp-direct-qualification.md#복귀-시험의-ssh-대상-확인)

브라우저 두 실행의 원본 실행 보고서와 각 공급자 영수증을 지문으로 고정했다. 두 실행에서 AWS 관리 이벤트 5건, GCP 관리 이벤트 4건을 각각 읽어 독립 TLS 감사 원장에 저장했다. 같은 실행의 시간 범위·등록 자원과 대조했고 재전송에 추가된 행은 없었다. 다른 고객·앱 조회와 수집자 계정의 직접 원장 읽기는 거부됐다. 승인·효과는 만들지 않았고 전체 감사 범위는 `UNKNOWN`을 유지했다. `browser-cloud-audit/{aws-gcp,gcp-aws}/report.json` SHA-256은 각각 `9c9fa67c2b3997e8abb275fd3955add039ac1bf7106ea0a9e2c2811c2aa7f305`, `fa1775144393c79f53f64dcd9b60ac63aff2cff0b056287032f612a978979458`이다.

AWS→GCE→AWS 복귀 실행의 첫 감사 조회는 AWS 한 건·GCP 네 건만 확인돼 분류 검사를 보류했다. 같은 실행과 양쪽 영수증을 사용한 재조회에서는 AWS 다섯 건·GCP 네 건을 독립 TLS 원장에 저장했다. 같은 기록 재수집에서 추가된 행은 0건이었고, 다른 고객·앱의 조회와 수집자 계정의 원장 직접 읽기가 거부됐다. 관측은 승인·실행 권한을 발급하지 않았으며 전체 감사 범위는 `UNKNOWN`이다. 첫 조회와 재조회 `report.json` SHA-256은 각각 `487dda01a5ab0579194c1f46adb005973e9df429c907edbee373e883948f2617`, `6ff3aecf1127041305627ed8898e0491b3ef0f772ef5d595bc33a0359e1be568`이다.

12:26 KST 공급자 조회에서 이번 작업의 AWS 실행 20회와 GCP 실행 11회의 소유 범위를 다시 확인했다. 전용 인스턴스·디스크·네트워크 및 AWS 전용 IAM 역할의 잔존 수가 모두 0이었다. 별도 DNS·로드밸런서·함수·리전 비밀의 정리 영수증도 대조했다. `final-cloud-cleanup-readback.json` SHA-256은 `88646093a2fdefeada1ad7ce77dd6a966b83c5e950acadcc0cbf2e6dd1e4f746`이다.

## 릴리스 이미지 검사와 콘솔 회귀

`72f7225`의 앱·PostgreSQL·HAProxy 빌드 입력이 기존 AMD64·ARM64 OCI 아카이브 여섯 개의 고정 입력과 일치했다. 각 아카이브를 새로 검사해 이미지 설정과 레이어를 다시 대조했다. 고정한 Trivy DB에서 미분류를 포함한 발견은 0건이었고 예외는 사용하지 않았다. 전용으로 적재한 로컬 이미지를 회수했다. `release-image-rescan/source-compatibility.json` SHA-256은 `5683e7cf2d0aa6186da7837cc30248e5357e91ed15394ed015c2c9589580299f`다.

`344df77` 전체 기본 회귀는 3,273개 통과, 별도 실행 조건 시험 1,247개 제외였고 Starlette 테스트 전송 경고 한 건이 남았다. 콘솔 빌드와 시험 183개가 통과했다. `89c4fa9`에서는 인증 브라우저에 실제 비용 기록과 합성 비용을 각각 연결해 시험 두 개씩을 통과했다. 앞선 기본 브라우저 시험에서는 Harbor 후보 조회 단계가 한 번 실패했다. 원인은 미확정이며 후속 실행에서는 통과했다. `latest-regression/pytest.log`, `measured-cost-browser-diagnostics/{results,default-results}/run.json` SHA-256은 각각 `34b13b2ec159a08abdf1c8f537a858048828dbd5a2c76a3edfa92724d49841ce`, `ae1eb7e6415038bd529d0506e3a6128388bb279679ece9709e46d4fc6445be96`, `848fbe1cfc2a5eac990a8d0e4a19405575157fdc14065661008e4e05e1e0dc`다.

`6e2cc5e`의 전용 TLS PostgreSQL에서 운영 API 재시작, 보안 보류와 권한 회수, 쓰기 정지 시간 제한, 같은 실행의 검증 근거 대조를 독립 시험으로 다시 확인했다. 네 묶음에서 각각 4개, 7개, 5개, 13개가 통과했고 전용 DB를 회수했다. `current-runtime-and-protection` 아래 `service-runtime`, `protection`, `cutover-budget`, `program`의 `run.json` SHA-256은 각각 `308cb5f46f76db3b9b6955ce7cea7c998b95f050967d4926ac1fc2f74da22b37`, `2b51c86417aba69deee0cd0f03294717833c7a74a013fc434d9e32edf6db3d06`, `e5b20586307099c7db8d20eb9c982a75ae21cdf53bbcf968b40727cef6c615cf`, `a55564865497ec4df4161b5a869a301198cdd78dda38df405ab5d35c8fd12abc`다.

`0c1d72f`는 PostgreSQL 발행과 복제 슬롯 조회에 같은 TLS 연결을 사용한다. 두 조회 결과는 매번 대조한다. 전용 TLS DB 시험은 326개 통과·실행 조건에 따른 제외 7개였다. 기본 회귀는 3,275개 통과·제외 1,249개였고 Starlette 테스트 전송 경고 한 건이 남았다. 콘솔 빌드와 시험 183개를 통과했다. 같은 커밋에서 실제 Chromium·Keycloak·HAProxy와 독립 PostgreSQL을 연결한 온라인 복제 및 안정화 시험도 통과했고 전용 DB를 회수했다. `final-code-validation`의 `core/run.json`, `pytest.log`, `console-test.log`, `journey/run.json` SHA-256은 각각 `b1555c4ac2bf21c1e0336942ffe16f926036c996167f632d878f9c956edb7d66`, `ce083c04176679b76b847d83717f2bbe3359b1ee0ec60f03e7a4f3f66c0e9c7e`, `808e52fa3cb248a25978038f2d4970bcfe459ee440ac32421137fb45d02d4b11`, `2d9cf284fc27c1d87f05d534495b44cf7a8e221a552a96052bee1462aa538030`이다.

`4fda69c`에서 Azure 인벤토리·Blob·Key Vault·가격 계약과 AWS·GCP 청구 귀속을 함께 재검증했다. 첫 실행은 169개를 통과했으며 로컬 HTTPS 시험 한 건이 샌드박스의 포트 바인딩 제한에 걸렸다. 루프백 수신이 허용된 재실행에서는 실제 로컬 TLS의 고정 Blob 버전과 잘못된 TLS 상대 거부를 포함해 170개가 통과했다. Azure 실서비스를 호출하거나 자원을 만들지 않았다. `final-provider-evidence-regression`과 `final-provider-evidence-tls-retry`의 각 `pytest.log` SHA-256은 `4c99392a0b62657d8c1db85e0b32f3824044ed689a03a3b6374f7da327da9e87`와 `17e5c5ef22dc1c0954aff337d262d4145e768620c10a7142ddf54e65c8118c57`이다.

## 쓰기 정지 중 접수 증거의 계정 권한 확인

`66bdf5a7`에서 조회 계정이 접수·전환 근거를 바꿀 수 있는지 스냅샷 조회 전에 확인했다. 전용 TLS PostgreSQL에서 접수 권한을 가진 계정과 조회 계정에 일시적으로 부여한 권한 다섯 가지를 각각 거부했다. 임시 권한은 각 검사 뒤 즉시 회수했다. 첫 실행에서는 제어 스키마에 접근할 수 없는 계정의 권한 검사 순서가 잘못됐고, 수정한 실행에서는 13개가 모두 통과했다.

같은 계획의 주문 2건을 최초 접수·클라이언트 확정·목적지 DB에서 모두 확인했다. 그중 1건은 원본 쓰기 차단 중 접수됐다. 다른 실행·다른 업무 프로필은 거부됐고 필수 관측이 누락되면 판정은 `UNKNOWN`이었다. 별도로 기록한 3,600건 지속 부하의 표본과 합산하지 않는다. 전용 DB를 회수했으며 신규 클라우드 자원과 운영 자격 발급은 없었다. `sova-observer-authority-verified.6AKciuRs/results`의 `run.json`과 `independent-program-client-report.json` SHA-256은 각각 `2b6147acac10816d6f4b3cc9f247bbc9c788d601efdbe6b75fd043d4f2c241bc`, `c42f6fb8cc0180735a671d7bcf6f3c7a384ba3a5f47cfa840e91384bc3b8211d`다.

## 3,600건 지속 부하의 주문 단위 원문 대조

`2e1d4963`에서 전용 ARM64 Debian 6 vCPU VM과 독립 TLS PostgreSQL 세 곳으로 주문 3,600건을 62.5ms 간격으로 발행했다. 클라이언트 네 개가 남긴 원문을 각자의 단조 시계에서 검산했다. 모든 주문이 첫 전송 기한을 지켰고, 최장 첫 전송 지연은 36.743ms였다. 3,600건이 최초 접수·클라이언트 확정·목적지의 금액과 영수증 대조를 통과했다. 예정 시각부터 확인까지 p95는 1,118.31ms, 최장은 2,134.99ms였다. 조회 실패는 0건이고 같은 전환 원장의 쓰기 정지 상한은 524ms였다.

첫 로컬 시험의 목적지 조회 계정은 기본 접속이 차단돼 실패했다. 명시적인 DB 접속과 스키마 조회 권한을 부여한 뒤 VM에서 17개가 통과했다. 시험 계정, 세 DB, VM과 디스크를 회수했고 클라우드 자원을 만들지 않았다. 이 시험은 등록된 운영 프로그램의 서명 증거 제출과 운영 자격 발급까지 포함하지 않는다. `8a2d29bc`는 서명된 주문 완료 요약의 허용 건수를 등록·수집과 같은 10,000건으로 고정했다.

원문은 `sova-sustained-client-evidence.nbwDvbO0/results`에 보존했다. `run.json`, `result.json`, `durable-order-independent-arrivals.json`, `intake-client-evidence.json` SHA-256은 각각 `114292a37d1c0e2a0f31bddf7a0fa226c764f9eaa9daec42732634d5785d8856`, `de80deb7fba6b4b59be56429b193a58067b44a135bffa056c355ae3506304314`, `da6e55dbd67aafba62d3e0929f85c597ceca51a5dc1a8029f5baabccbc170ba5`, `b63135517c292a28cffc2159829c6e66596624aaaa49fe27cd68bc4de3588bb8`다.

## 지속 부하를 등록된 이전 계획과 서명 판정에 연결

`c34b6f15`에서 실행 전에 업무량과 프로필을 등록했다. 먼저 로컬 TLS DB의 360건으로 API 제출과 판정을 확인했고, 이후 같은 코드로 ARM64 Debian 6 vCPU VM에서 62.5ms 간격의 3,600건을 시험했다. 3,600건의 최초 접수·확정·목적지 DB 대조가 일치했다. 원본 쓰기 차단 중 독립 계정이 접수 10건을 읽었다. 쓰기 정지 상한은 1,397ms, 예약부터 확정까지 p95는 1,116.16ms였다. API가 서명된 원문 지문을 HTTP 201로 받고 처음 등록한 실행을 `verified`로 표시했다. 조회자 제출과 같은 키로 서명한 다른 실행의 제출은 거부했다. 별도 검증 채널에는 통제된 시험 값을 사용했다.

360건 원문의 완료 시간을 검산했을 때 예약부터 측정한 최장 지연은 2,138ms였고 기존 서명 요약은 2,135ms였다. `cddc257d`부터 예약 시각을 완료 지연의 시작점으로 사용한다. 같은 첫 전송 결과가 허용 범위여도 전체 완료 예산을 넘으면 실패한다. `02747783`의 로컬 TLS 이전 판정 회귀 13개가 통과했다. `sova-program-offered-deadline.V2RoXsIk/results/run.json`의 SHA-256은 `0a08350debd807bf930a94cfe030f8a483cd3ba78653d8fcba98126bd5447134`다.

첫 온프렘 실행의 시험 DB·VM·디스크를 회수했다. `sova-sustained-intake-program.L5OOLXoz/results`의 실행·정리·서명 수락·검증자 원문 SHA-256은 순서대로 `ef5d47e8cdfae8a9c757759df7b52e12b56e9f4df199b281243373f8c3804c9c`, `38046e06e63768a9c5ffe8010eff5e5367dcb416e518d726ffb314c259612e0a`, `0b45ed5dbaedd921922a4ab3b984b75cc10bfaf2d2ef0cd1297e01ad5c8dd526`, `7062faee94aaadbc559c5c7d6824a1278bcf94bca71075b1ec1e40131055529b`다.

예약 시각 보정과 실제 HTTPS 게시를 포함한 `02747783`의 첫 3,600건 재시험에서는 전부 접수·확정됐고 목적지 금액과 영수증이 일치했다. 첫 전송 3건이 62.5ms를 넘었고 최장은 144.577ms였다. 가장 늦은 요청은 예약 후 142.802ms에 주문 기록을 시작했다. 속도 기준 미충족으로 서명 게시 전에 멈췄으며 전용 DB·VM·디스크는 회수했다. `sova-sustained-intake-tls.oAMR0bS0/results`의 `run.json`, `result.json`, `intake-program-client-report.json` SHA-256은 각각 `a0a9a41452149fbb3f9e22297f8501c00fc60b4f51866ef0578639b3ac744745`, `b87bfd2b945a231a809a344d9e4680e42224e8e6622f0703871a7e2a757a1601`, `5158c9a8c31268bc14c83a1b967ea7c8192891e598fd96aff0080dd75b821fd1`다.

`52610e71`에서 시간 초과의 서명 게시와 안정화 거부도 대조할 수 있게 했다. 로컬 전용 DB에서 서명된 시간 기준 실패가 안정화 완료를 거부하는 시험을 포함해 13개가 통과했다. 별도 시험에서는 360건을 실제 HTTPS로 서명 게시한 뒤 저장된 서명과 원문을 검산했고 이전 실행을 확인했다. 해당 부하 시험 17개가 통과했다. `sova-intake-signed-rejection.VtEhVzsh/results/run.json`과 `sova-intake-program-tls-moderate.ujy22elT/results/run.json`의 SHA-256은 각각 `4832b667b754405f34688b0f34392ed3c80d5fbb597fed90e3588b8f86693b19`, `04759d11fa90c56c6585f52ce520a1835b0ad1834d37bddb53858130bcc17d71`다.

### 서명된 3,600건을 실제 HTTPS로 제출한 재시험

`52610e71`로 동일 Debian ARM64 이미지의 전용 7 vCPU VM을 구성했다. 서버는 가상 CPU 3개, 클라이언트 네 개는 각각 다른 가상 CPU 한 개를 사용했다. 앞서 6 vCPU에서 네 개를 클라이언트에 배정한 시도는 기존 시험기의 서버 CPU 하한 검사에서 중단됐으며 해당 VM을 정리했다.

225초 동안 들어온 주문 3,600건 모두가 62.5ms 안에 처음 전송됐다. 원문에서 독립 검산한 최장 첫 전송 지연은 26.582ms였다. 첫 접수·클라이언트 확정·목적지 금액과 영수증은 모두 일치했다. 쓰기 차단 중 접수돼 이후 목적지에서 확정된 주문은 14건이었다. 쓰기 정지 관측 상한은 1,637ms, 예약부터 확정까지 p95는 1,125.10ms였다. 서명 요약의 완료 시간 상한은 4,205ms였고 원문 재계산 결과와 일치했다. 조회 실패는 0건이었다.

등록한 검증자의 서명을 인증된 로컬 HTTPS API가 HTTP 201로 수락했다. 재전송 결과는 동일했고 다른 실행의 서명은 거부됐다. 서명, 증거 원문 지문, 동일 실행 결속을 다시 검산했으며 판정은 `verified`였다. 선행·후속 판정 영수증을 모두 확인했다. 전용 DB·VM·디스크를 회수했다. 시험은 단일 전용 온프렘 VM의 합성 부하를 사용했으며 다른 테마의 운영 통제는 통제된 시험 값을 사용했다. 고객 운영 자격은 해당 환경의 반복 시험과 별도 인수로 확인한다.

`sova-sustained-intake-7cpu.qD55XWbn/results`의 실행·정리·서명 수락·검증자 원문 SHA-256은 순서대로 `90a24afccc38641b4261713e79d6fc8167ef3e01822f30a3d7e8afb50051b594`, `811653beeefedba8dce7fb6066b22c941cdab06698636049ce69f3462d4cc571`, `89d38d295d67db03f7fc2e20454daeffa17d6094fd1fb395aeaef8d972a18eac`, `34e40435b6ab1fe206b816ad8892f2cc1659b5fa4128a24a9226534f34ab2673`다.

## 등록된 DB에서 주문 증거를 수집하는 명령과 조회 시간

`103de8aa`에서 운영자가 같은 실행의 주문 일지를 동결하고, 실제 제어 원장에서 쓰기 차단 중 접수 증거를 수집하며, 별도 목적지 PostgreSQL에서 금액·영수증을 대조해 서명하는 명령을 연결했다. 독립 로컬 TLS DB에서 주문 2건과 차단 중 접수 1건을 확인했고 등록된 검증자의 서명을 API가 HTTP 201로 수락했다. DB의 식별자가 다르거나, 일지 지문이 다르거나, 보존한 접수 내용이 원장과 다르거나, 목적지 계정에 열 수정 권한이 있으면 서명을 거부했다. 첫 시험은 DSN에 포함된 연결 시간 제한을 받아들이지 못해 실패했다. 해당 옵션을 받아 상한 3초를 적용한 뒤 프로그램 검증 13개가 통과했다.

같은 범위의 업무 효과를 한 번에 집계하도록 목적지 조회를 변경했다. 주문 20,000건이 있는 전용 로컬 TLS PostgreSQL에서 동일한 결과를 대조했다. 3,600건 조회는 2,541.338ms에서 23.924ms, 10,000건 조회는 6,787.910ms에서 47.162ms였다. 의도적으로 미완료 업무 효과가 추가된 주문의 효과 건수도 일치했다. 측정에는 TLS 연결과 DB 응답 읽기가 포함된다. 이 시간은 한 환경의 측정이며 AWS·GCP에서 새 명령을 사용한 전용 운영 인수는 남아 있다. 시험 DB는 모두 회수했고 신규 클라우드 자원은 없었다.

`sova-intake-commands-crosschecks.NpDTChJt/results`의 실행·명령 판정과 `sova-destination-receipt-benchmark.Vr6p29Eo/results.json`의 SHA-256은 각각 `167f06a8cfc2bbc2f42897e5164a7813b47d5ba2e606e572ed37ce19b8d31885`, `473018b019972ec6e6bc3eeffb65afbf1dd07b5ba43004bf2bc7e80d4a2adc2b`, `d73df30cf132ae8175aa04f9576ed720533e2b54f679d12455917aaca11cba69`다. [수집·게시 순서](../design/durable-order-intake.md#등록된-읽기-계정에서-주문-증거를-게시하는-순서)

### 지속 부하에서 운영 수집 명령을 직접 실행

`fdf8dc80`의 지속 부하 검증에서 세 개의 독립 로컬 TLS PostgreSQL과 네 개의 발행기를 사용했다. 운영 CLI를 각각 별도 프로세스로 실행해 쓰기 차단 중 접수 기록을 읽고, 발행기 네 곳의 일지를 동결한 뒤 목적지의 조회 권한 전용 계정으로 금액과 영수증을 대조해 서명했다. 첫 실행에서 조회 연결에 필요한 클라이언트 인증서가 빠진 것을 발견했다. 인증서를 유지한 재시험에서 프로그램 회귀 13개와 부하 시험 17개를 통과했다.

250ms 간격의 주문 360건을 모두 최초 시도에 접수·확정했다. 쓰기 차단 중 접수된 주문 네 건은 목적지에서 확정됐다. 쓰기 정지 관측 상한은 1,616ms, 예약 시각부터 주문 확정까지 최장 4,206ms였다. HTTPS API는 서명을 HTTP 201로 수락했고 재제출에 같은 응답을 돌려줬다. 다른 실행의 서명은 거부했고 등록한 실행의 상태는 `verified`였다. 별도 운영 통제에는 시험 값을 사용했다.

프로그램 실행, 부하 실행, 서명 수락, 주문 증거 원문의 SHA-256은 각각 `1c678461c187fbdf9328493c043fd0338f82cde6986e137bb90fe83f548bb2b2`, `34b807a144c2b139865962e07222d240d54038e87a034b311a9d055035b52e14`, `683c44d88bc7712e95fef10b32c22b658395d2aefbdb33f31ab44e2cf4cd5485`, `339d23f5dd6d5adfe9c4b9c686ccfc70f70b2907799d3ee9672be490b4959fb1`이다. 시험 DB는 회수했다.

AWS와 GCP DB를 같은 실행에 묶는 전용 옵션도 추가했다. 서명 조건 미충족, 한쪽 누락, 같은 공급자 지정, 옵션 미선택의 네 경우는 자원을 만들기 전에 거부됐다. 새 옵션으로 실제 두 클라우드를 연결하는 시험은 아직 실행하지 않았다. [실행 범위와 재현 명령](aws-gcp-direct-qualification.md#awsgcp-db-페어의-서명된-주문-부하-검증)

같은 커밋을 전용 ARM64 Debian 7 vCPU VM에서 62.5ms 간격으로 시험했다. 3,600건 전부 첫 시도에 접수·확정됐고 목적지의 금액과 영수증도 일치했다. 쓰기 정지 상한은 1,947ms였다. 최초 전송 7건이 시간 기준을 초과했다. 독립 검산한 최장 첫 전송은 121.857ms였다. 가장 늦은 표본은 새 TCP 연결 없이 작업 시작 후 전송 처리에 진입하기까지 108.326ms가 걸렸다. 다른 표본에서는 예약 작업의 첫 기동 지연과 새 TLS 연결 지연도 관측했다.

실제 HTTPS API가 서명된 `FAIL`을 HTTP 201로 수락했고 실행은 `incomplete`로 남았다. 등록 실행과 서명의 원문 지문을 재검산했다. VM·디스크와 전용 DB를 회수했다. 실행, 회수, 서명 수락, 주문 증거 원문의 SHA-256은 각각 `3089583954ba7b59b290b20f9163c1748c5566b6380ea5c815e44a0dd9e5e01b`, `5a3a5ec5b049a459e16116bc29af4e26853c3261ef18327c11f7acad7be4d89c`, `5a549371059cbe7f56967887e88f8d884fcdc266e69f84ef28413221bf2e2255`, `6d500326ea89099f198401d35108d68345de2d90deb4934b8f4c62d53bc2c737`이다.

`295f24a3`에서 서명 준비와 출력 경로를 확인한 뒤 원문을 보존하도록 순서를 바꿨다. 재시도할 때 이미 보존된 원문이 새 측정과 일치하는 경우에만 새 서명 출력을 허용한다. 미등록 발급자, 같은 출력 경로, 다른 원문을 거부하는 경우와 동일 원문을 재사용하는 경우를 포함해 실제 로컬 TLS 프로그램 회귀 13개가 통과했다. 전용 DB를 제거했다. 실행 보고서의 SHA-256은 `af787b3f712bf40ba0ab1314080da266821f4eb85338327904289b1fb3bcf784`다.

### 최초 전송 전에 주문 일지를 한 번에 저장

`a50fd571`부터 예약 시각, 주문 의도, 최초 시도를 SQLite의 한 트랜잭션으로 저장한 뒤 HTTP를 전송한다. 기존 세 번의 커밋을 한 번으로 줄이고 `synchronous=FULL`을 유지했다. 처음 기록이 거부되면 세 레코드를 모두 되돌린다. 단위 시험 70개가 통과했고, 실패 뒤 재시도와 읽기 전용 재접속에서도 세 레코드가 함께 보존됨을 확인했다.

Mac에서 저장 경로만 번갈아 각 600회 측정했다. p95는 1.724ms에서 0.805ms로 줄었다. HTTP와 이전 실행의 지연은 이 측정에 포함되지 않는다. 측정 파일의 SHA-256은 `a796c14f42a440ac988abe13614bdd88ddb45c96b357fdce295bbc7dea7b44e6`이며 전용 SQLite 파일을 회수했다.

독립 TLS DB의 250ms 부하에서 주문 360건을 첫 시도에 접수·확정했고 서명된 실행이 `verified`였다. 쓰기 정지 관측 상한은 1,174ms, 주문 일지 커밋은 p95 3.29ms, 최장 5.17ms였다. 부하 회귀 17개가 통과했고 전용 DB를 제거했다. 실행 보고서의 SHA-256은 `53fb17b22961477cc4c6dd150929dd9583002601307ea20719c508d7aa629ed3`다.

같은 `a50fd571`로 독립 ARM64 Debian 7 vCPU VM에서 62.5ms 간격의 주문 3,600건을 다시 실행했다. 최초 접수·클라이언트 확정·목적지 금액과 영수증이 모두 일치했다. 쓰기 차단 중 접수된 11건도 확정됐다. 독립 검산한 최초 전송 최장은 32.261ms였다. 쓰기 정지 관측 상한은 1,264ms, 예약부터 확정까지 p95는 1,118.89ms, 일지의 최초 커밋 p95는 0.57ms였다. 전송 기한 초과와 조회 실패는 각각 0건이었다.

등록 계정으로 읽은 원문을 운영 CLI로 서명해 HTTPS API의 HTTP 201을 받았다. 재제출 응답이 일치했고 다른 실행의 서명은 거부됐다. 실행 상태는 `verified`였다. 독립 검산에서 원문 지문, 서명, 실행과 주문 3,600건의 결속을 확인했다. 전용 DB·VM·디스크를 회수했다. 두 VM 실행의 시간 차이는 일지 변경의 영향만 분리해 측정한 수치가 아니다. 합성 부하와 시험용 승인 계약을 사용했고 이 새 경로의 AWS·GCP 실환경 부하 및 고객 운영 인수는 남아 있다.

실행, 회수, 서명 수락, 주문 증거 원문의 SHA-256은 각각 `6edb402dbc93433542c583d31714c0dd30c77f017b5da065ae1b0fc27993e43c`, `c7dd73ffb119c52633697465631f6a6568bd16fd1fa4acf3aa9dda98f6c6685f`, `7579284fa7b95a7ffa2e57fb916d851d07799865689bdb5a8546e1fae7dbbbcf`, `e85d1b350513a173e87c22b1d187f357076b962fdd498c36e1dde3db6195b7b0`이다.

### 12월 17일 · 서명 부하의 양쪽 공급자 사전 점검

`0bbe7da8`부터 양쪽 공급자의 준비 조건이 확인돼야 서명 부하 시험이 자원을 만들 수 있다. 별도 읽기 전용 모드도 추가했다. 실제 개인 AWS와 GCP에서 신원과 이미지 조건을 두 방향으로 확인했다. AWS가 출발지인 기본 실행에서는 EC2 Instance Connect 역할이 없어 중단했다. GCP가 출발지인 읽기 전용 실행에 임시 역할 사용 옵션을 넣었을 때는 두 공급자가 준비 상태로 기록됐다. 역할과 과금 자원을 생성하지 않았다. 두 보고서 모두 실제 부하 시험의 `passed`는 거짓이다.

공급자 범위, 등록, 사전 점검 회귀 45개가 통과했다. 읽기가 실패한 경우와 역할이 빠진 경우, 읽기 전용일 때 로컬 DB와 클라우드 생성 경로를 호출하지 않는 경우를 확인했다. AWS 출발·GCP 출발 점검 보고서의 SHA-256은 각각 `6a721a22b2484980b76290a7a837146962b6cc0a37d1593ee3cb00506435d1dc`, `b1b1d083f99df07ad5415bd24f68cf02a363e057810cd42cb8f614429e8d3efa`다. [AWS·GCP 실행 및 사전 점검 절차](aws-gcp-direct-qualification.md#awsgcp-db-페어의-서명된-주문-부하-검증)

### 12월 17일 · PostgreSQL 복제 정리의 접속 횟수 단축

`b42f7195`에서 복제 정리 중 출발지와 목적지의 관리 연결을 각각 하나씩 재사용한다. 목적지 구독의 등록 범위를 확인한 연결에서 구독을 비활성화하고 슬롯을 분리한다. 출발지에서는 매 조회가 최신 슬롯 상태를 읽도록 자동 커밋을 사용하며, 슬롯 제거를 확인한 뒤 등록된 발행을 제거한다. 슬롯을 계속 사용하는 경우에는 제한 시간 뒤 발행을 남긴다. 별도 읽기에서 두 환경의 구독·슬롯·발행 부재를 확인해야 최종 변경 적용이 완료된다.

서로 다른 로컬 TLS PostgreSQL에서 관리 연결을 빌릴 때마다 75ms를 대기하도록 한 뒤 기존 코드와 개선 코드를 각각 세 번 시험했다. 복제 정리의 연결 횟수는 출발지 5회·목적지 2회에서 각각 1회로 줄었다. 정리 시간 중앙값은 622.406ms에서 193.253ms였다. 해당 측정은 연결 대기를 더한 로컬 재현이며 클라우드 간 지연 실측은 미확인이다. 첫 측정 시도는 macOS 소켓 경로 길이 제한으로 시작 전에 중단됐고, 짧은 경로로 재실행했다.

별도 독립 TLS DB에서 구독의 등록 범위와 충돌 객체 보존을 검증했다. 250ms 부하 시험에서는 주문 360건 모두가 최초 전송 시간 기준을 충족했고 각 주문의 목적지 데이터가 일치했다. 쓰기 정지 관측 상한은 1,579ms였으며 서명된 실행은 `verified`였다. 두 시험과 비교 측정에 사용한 전용 DB를 회수했고 클라우드 자원을 만들지 않았다. 구독 시험, 부하 시험, 비교 측정 보고서의 SHA-256은 각각 `23d47da545cbee75de5356229b48546ea2ef622604622f32406dc68155cd9673`, `2ca109f468945c97b6e6d80465e7d8fe6769d97b02ce6440b272c6d8f8e57b06`, `2d0966d6f35c0130973d0b4dfd7905e5a3dfa334d81cbc8df29447305ec4a1b1`이다.

같은 고정본의 핵심 TLS PostgreSQL 회귀는 336개 중 326개가 통과했고 별도 환경이나 조건이 필요한 10개는 제외됐다. 전용 DB를 회수했다. 실행 보고서의 SHA-256은 `25b43e6af7f78236c7355f33867b8227eb72d08f38947e10b9934a67531d59ff`다.

### 12월 17일 · 같은 실행의 쓰기 정지 단계 기록

`886b2974`는 제어 DB에서 읽은 최초 요청과 최종 확인 시각을 주문 검증 원문에 포함한다. 시각과 명령 지문을 같은 이전 계획 및 쓰기 정지 구간과 대조하고, 서명이 참조하는 원문 지문에 포함한다. 단계 시간은 해당 단계의 첫 요청부터 최종 확인까지이므로 재시도나 대기를 포함할 수 있다. 시각의 순서나 소속을 입증할 수 없으면 단계 기록은 `unavailable`로 남긴다. 이전 자격은 기존 계약과 검증 조건으로 평가한다.

독립 TLS PostgreSQL의 주문 360건 시험에서 모두 첫 전송 시간 기준을 충족했고 목적지 대조와 서명이 통과했다. 쓰기 정지 관측 상한은 1,294ms였고 그중 최종 변경 적용의 요청부터 확인까지는 102ms였다. 부하 소스 `9b2d8e30`의 실행과 서명 원문 SHA-256은 각각 `e0f4ef8c12ef705ce4126b35e9d057f8863bfd776bda4218aaa292e98f595d38`, `a06cdbed7d59da3b7c2ea9dfdefd636a1ac2246d265348aab8590589702447b2`다. 마지막 고정본의 별도 프로그램 시험 13개에서는 오프라인 복사의 단계별 시각을 읽고 다른 쓰기 정지 경계를 거부했다. 보고서 SHA-256은 `6be945a461c1f38c437b084cb0de064efef546fe1a513c674ab20c8bccdb5166`다. 두 시험의 전용 DB는 회수했다.

360건 실행의 서명과 원문을 독립 검산했다. 전체 1,293.037ms 중 여섯 단계의 요청부터 확인까지 합계는 389.322ms, 단계 사이 합계는 903.715ms였다. 가장 긴 간격은 최종 상태 확인 뒤 목적지 활성화 요청까지의 719.519ms였다. 이 구간에는 시험에서 차단 중 접수를 확인하고 독립 근거를 제출하는 순서가 포함된다. 이 결과는 해당 로컬 실행의 구간별 관측값이다.

최신 커밋을 전용 ARM64 Debian 7 vCPU VM에서 62.5ms 간격의 3,600건으로 다시 실행했다. 모든 주문을 접수·확정했고 목적지 데이터가 일치했다. 최초 전송 다섯 건이 시간 기준을 넘었다. 원문에서 재계산한 가장 늦은 전송은 137.206ms였으며 이 표본의 일지 저장 호출은 110.335ms였다. 또 다른 표본은 예약 작업이 78.863ms 늦게 기동했다. 일지 호출 내의 저장장치 대기와 프로세스 일정 지연은 분리해서 확정하지 못했다.

서명된 증거에는 쓰기 정지 전체 1,669.906ms, 여섯 단계 안에서 642.900ms, 단계 사이에서 1,027.006ms가 기록됐다. 최종 변경 적용은 130ms였다. HTTPS API는 서명된 `FAIL`을 수락했고 실행은 `incomplete`로 남았다. 독립 검산에서 다섯 건의 전송 초과와 같은 실행의 여섯 단계 기록을 확인했다. 전용 DB·VM·디스크를 회수했고 과금 자원은 없었다. 실행, 회수, 서명, 원문 보고서의 SHA-256은 각각 `c15a15133eb464c09378b405f6646abde77336a3d8e2c0461c1087422dc1f9a9`, `d03fda9e60948a7975ea949a1604c4e9e2478c8c7379d8e2a02f89ba3cead516`, `a792259736202b1f561861e7061d25cf03aed79d3b5218774d5f2c7510d7c7bc`, `a9a84785d5ecb09f2fa9ad6424d86218a407b93b23b54012519f192c957038a6`이다.

### 12월 17일 · 같은 동기화 조건에서 주문 일지 비교

`44252683`에 전용 발행기별 배타적 WAL을 시험 옵션으로 추가했다. SQLite `synchronous=FULL`을 확인하고, 정상 종료 때 WAL의 커밋을 본 파일에 반영한 뒤 검증기에 전달한다. 프로세스 강제 종료 시험에서는 미정리 파일의 서명용 동결을 거부했다. SQLite로 복구한 뒤에는 커밋했던 주문·예약·첫 시도를 모두 읽었다. 기존 롤백 방식과 함께 단위 시험 72개를 통과했다. [SQLite WAL과 복구 규칙](https://sqlite.org/wal.html)

Mac의 독립 TLS PostgreSQL에서 WAL 모드로 250ms 간격의 주문 360건을 시험했다. 전부 최초 전송 기준을 충족했고 동일 실행의 목적지 대조와 서명 판정이 `verified`였다. 최초 요청 전 일지 저장 p95는 1.05ms, 스레드 CPU 시간 p95는 0.84ms였다. 쓰기 정지 상한은 1,205ms였다. WAL 부하 시험 17개와 기존 프로그램 회귀 13개를 통과했고 전용 DB를 회수했다. 두 실행 보고서의 SHA-256은 각각 `56dd4bd79c007262d72c9a127857a2e8f96cc1b5efce661597dca5e35d28d26f`, `79dbdeff2504df960099ab882ca2170855ea2e32108ec444fe4c84ad7521dca5`다.

같은 `44252683`과 전용 ARM64 Debian 7 vCPU VM에서 기존 롤백 저널과 배타적 WAL을 이 순서로 비교했다. 두 실행 모두 SQLite 3.46.1, 발행기 네 개, 주문 3,600건과 62.5ms 예약 간격을 사용했다. 두 실행 모두 전체 주문을 접수·확정했고 각 실행에서 서명과 목적지 데이터의 일치를 검산했다.

| 일지 | 최초 전송 기준 초과 | 최장 최초 전송 | 일지 저장 p95 | 쓰기 정지 상한 | 서명 판정 |
| --- | ---: | ---: | ---: | ---: | --- |
| 롤백 | 6건 | 111.805ms | 0.91ms | 1,253ms | `FAIL` |
| 배타적 WAL | 2건 | 119.106ms | 0.43ms | 1,189ms | `FAIL` |

WAL의 가장 늦은 요청에서 일지 저장 경과는 81.072ms, 스레드 CPU 계측은 81.058ms였다. 다른 초과 건은 예약 작업의 기동부터 50.203ms를 기다렸다. 각 모드를 한 번씩 순차 실행했으며 차이의 원인을 특정 자원으로 확정하지 않았다. VM·디스크와 DB를 회수했으며 신규 과금 자원은 없었다. 독립 비교, 자원 회수, 롤백 실행, WAL 실행 보고서의 SHA-256은 각각 `40073561a8c4af236e89f7263b0733d6fdb13a00f7147c5c05b39dc37092862c`, `a6fccf474e10539e7504c2ea2cb67f45bfc73e0ecaad8c20ddd8864b30d4bcd3`, `340c117c25eb9472103f73d93d850c41620449c3d2e517b84cc2dbcc648dfc17`, `0971cd849755ef848151898d57cc32590f392f9a5d790a4514e535721f5323b8`이다.

`d96ac7c0`는 새 주문 일지의 시도 이력에 요청 ID와 시도 종류로 인덱스를 추가했다. 이력 10,000건을 넣은 인메모리 SQLite에서 결과가 동일하면서 새 주문의 기존 시도 확인에 필요한 SQLite 가상 명령 수가 50,019개에서 23개로, 기존 주문의 제출 이력 조회는 30,015개에서 19개로 줄었다. 이 측정은 쿼리 실행 계획과 명령 수를 검증하며 운영 시간이나 전송 기한을 재는 시험과 별개다. 두 일지 모드의 단위 시험 72개가 통과했다. 이전 버전에서 만든 일지를 새 명령으로 열고 동결해, 기존 파일 구조와 동결 결과가 일치함도 별도로 확인했다. 조회 계획 비교 보고서의 SHA-256은 `3f3820f2284e3835b34ec70bbe54a9a9a996c96b56f76d2c1b2e69220dbb2416`이다.

같은 인덱스 고정본을 동일 사양의 전용 ARM64 Debian VM에서 배타적 WAL과 주문 3,600건으로 실행했다. 전체 주문이 첫 시도에 접수됐고 모두 확정됐다. 독립 대조에서 목적지 데이터가 일치했다. 처음 전송한 시각을 주문 일지에서 다시 계산한 결과 62.5ms 기준을 넘은 주문은 3건, 가장 늦은 최초 전송은 107.152ms였다. 제어 DB에서 보존한 쓰기 정지 구간은 1,423.791ms였다.

이 실행에서는 서명 명령이 종료 코드 2를 반환해 검증 서명이 생성되지 않았다. 당시 로그는 정해진 오류 문구만 남겼으므로 거부 단계와 원인은 미확정이다. 이후 서명 경로는 등록 DB 읽기 실패, 차단 중 접수 기록 불일치, 주문 대조 실패, 실행 결속 실패, 서명 저장 실패에 정해진 사유 코드만 남긴다. 서명 또는 발행이 실패한 부하 시험은 기존 실패 판정을 유지하면서 지연 계측 자료를 별도 비공개 파일에 보존한다.

첫 인덱스 시험의 전용 DB·VM·디스크를 회수했다. 클라우드 자원을 생성하지 않았다. 실행, 회수, 서명 전 주문 대조 보고서의 SHA-256은 각각 `ba94c0ca26df38e6be1070f5ba972276eef52c31eb5c34c5c2a959c84aa90977`, `431e82cb543176da46abb5665041f022e7e0541a4ff077e5397da18e44e52f65`, `b88296b623400962fa598a603d4fa1cab5a8d628863992654801e803ef84d181`이다.

### 12월 17일 · 쓰기 차단 중 접수 증거의 스냅샷 보존

`da8b1b83`의 고정본은 로컬 TLS PostgreSQL 프로그램 시험 13개를 통과했다. 등록되지 않은 서명자와 변경된 접수 증거에서 각각 지정된 사유만 반환하고 산출물을 만들지 않는 것을 확인했다. 동일 증거의 재서명과 게시도 확인했고 전용 DB를 회수했다. 실행 보고서의 SHA-256은 `2872800130dde2100e3eff1af457baf8767b35126ed94f63b98be9e8fe6a1909`다.

별도 PostgreSQL 17.12에서 첫 반복 읽기 스냅샷을 설정한 뒤 새 접수 트랜잭션을 커밋했다. 같은 시각 경계에 대해 첫 스냅샷에서는 1건, 새 스냅샷에서는 2건이 보였다. 두 결과가 달라질 수 있음을 재현했으며, 이전 부하 실행에서 일어난 거부의 원인까지 이 재현으로 확정할 수는 없다. 실행 보고서의 SHA-256은 `4cf5099439dd2eb47650078e1a567645902998dfe48ac58e3a091cbcc1cf5cc2`다. [PostgreSQL 반복 읽기](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-REPEATABLE-READ)

`8df0ff57`은 새 접수의 삽입 트랜잭션과 첫 조회 스냅샷을 보존한다. 서명할 때 같은 시각 경계·계획·접수 범위에서 처음 보인 트랜잭션의 행을 다시 대조한다. 주문이 집행 중 갱신돼도 삽입 트랜잭션은 유지된다. 이전 증거는 기존 전체 목록 대조로 처리한다. v5 설치 전에 접수한 행에 트랜잭션을 추정해 쓰지 않는다. [접수 증거 발행 절차](../design/durable-order-intake.md#등록된-읽기-계정에서-주문-증거를-게시하는-순서)

고정본의 독립 TLS PostgreSQL에서 프로그램 시험 13개와 접수 시험 17개가 통과했다. 주문 360건이 최초 전송 기준을 충족했고 모든 주문을 독립 대조했다. 쓰기 정지 상한은 1,185ms였으며 실제 HTTPS에 서명 증거를 게시한 실행이 `verified`였다. 별도 접수 회귀 13개에는 동시 커밋으로 인한 재조회 차이, 원래 조회 집합 유지, 집행 중 행 갱신, 삽입 트랜잭션 변경 권한 거부, 과거 행에 삽입 트랜잭션이 없는 경우를 포함했다. 전용 DB는 모두 회수했다. 프로그램, 접수 부하, 동시 커밋 회귀 보고서의 SHA-256은 각각 `e3e828145bbdc684f8eaac5775597a8d16fdb05031b838a75d64cd383c4c99d0`, `a1d5023c9b8f3e91e0fd7e8c31bdd663c0868d6c5f5dd6749b8c22c9efa60515`, `c0f64788745e716b3e50b7fe9931f5f6f3238466ebe91d7f6ea2609198cfe62e`다.

스냅샷 보존을 적용하기 전인 `da8b1b83`을 전용 ARM64 Debian VM에서 재실행했다. 주문 3,600건은 모두 확정됐고 목적지의 금액·영수증이 일치했다. 서명 명령은 `fenced_witness_changed`를 반환했다. 기록을 독립 검산한 결과 최초 전송 11건이 62.5ms를 넘었고 최장은 155.811ms였다. 가장 늦은 요청이 예약 작업을 시작하기까지 109.884ms가 걸렸으며, 쓰기 정지 상한은 1,471ms였다. 같은 호스트에서 별도의 로컬 회귀도 실행했으므로 이전 시험과 직접 성능 비교에는 사용하지 않는다. 전용 DB·VM·디스크를 모두 회수했다. 독립 검산 보고서의 SHA-256은 `13b5366b42819c18d660bd7a66f8d1577ee9ba21285b02e33d5a78afd844f869`다.

스냅샷 보존을 포함한 `ef665dee`를 같은 사양의 전용 ARM64 Debian VM에서 실행했다. 주문 3,600건을 모두 확정했고 목적지 대조도 통과했다. 최초 전송 기준을 넘은 주문은 6건, 최장은 93.101ms, 쓰기 정지 상한은 1,517ms였다. 서명 도구는 증거를 만들었고, HTTPS API가 서명된 `FAIL`을 수락했다. 실행은 `incomplete`로 남았다. 독립 검산에서 서명·원문·실행 참조가 일치했고 기존 63ms 서명 계약을 사용했다. 로컬 DB·VM·디스크를 회수했다. 독립 검산 보고서의 SHA-256은 `f6b250d856e084b80ffd6bcd068bc417692791adb46cec0801de2e16e92a9d91`이다.

같은 시험의 단계 계측에서는 기한을 넘긴 표본에 예약 작업 기동 지연 75.729ms, 일지 저장 경과 64.447ms, HTTP 요청 헤더부터 본문 전송까지 75.343ms가 각각 관측됐다. 세 수치는 서로 다른 주문의 구간이다. VM 내부 CPU 제한 횟수는 네 발행기에서 모두 0이었으며, 수집한 자료로 호스트 스케줄링과 발행기 내부의 대기를 분리해 확정할 수는 없다.

### 12월 17일 · 소수 밀리초 전송 기한의 서명 검증

`eab919b0`에서 부하 예약 간격을 정수 마이크로초로 등록한다. 기존 부하 시험은 62.5ms 간격을 서명 계약에 63ms로 올려 기재했으므로 시험과 서명의 기준에 0.5ms 차이가 있었다. 새 경로는 나노초 시각으로 판정해 62.5ms와 62.500001ms를 가르고, 최대 지연은 마이크로초로 올림해 서명한다. 기존 밀리초 계약에는 기존 증거와 판정을 유지한다. 콘솔은 두 계약의 시간을 밀리초로 표시한다.

`c959cac2`의 Python 시험 129개와 콘솔 시험 183개가 통과했다. 전용 로컬 TLS PostgreSQL로 등록 계약 두 단위의 경계, 초과, 서명 조회와 실행 단계의 근거 대조를 포함한 프로그램 시험 14개를 통과했다. 250ms 간격의 주문 360건을 독립 대조하고 마이크로초 계약으로 서명한 접수 시험 18개도 통과했다. 최대 최초 전송 시간은 서명 기준 149,221µs였고 쓰기 정지 상한은 1,426ms였다. HTTPS 게시 뒤 실행은 `verified`였으며 두 시험의 전용 DB를 회수했다. 프로그램과 부하 실행 보고서의 SHA-256은 각각 `7d1596d4689ee2500670e888dd1f1498dbd7481889f19d49ed77849b7babe527`, `b4d11ef05f576937fd612e488886fc2ebf468fdf1c0cbce6336810a6c03b3db3`이다.

바로 앞 프로그램 실행은 pytest 14개가 통과했지만 시험 집계 코드가 이전의 13개를 기대해 전체 보고가 실패했다. 같은 코드를 수정하는 동안 끝난 별도 부하 실행도 소스 변경 감지로 전체 결과에서 제외했다. 위 결과는 두 시험을 `c959cac2`에 고정해 다시 실행한 것이다.

같은 `c959cac2`로 전용 ARM64 Debian 7 vCPU VM에서 62,500µs 계약을 적용해 주문 3,600건을 시험했다. 모두 첫 시도에 접수돼 이후 확정됐으며, 재제출과 조회 실패는 0건이었다. 목적지 금액과 영수증은 일치했다. 최초 전송 기한 초과 5건과 최장 132.996ms를 원본 일지에서 재계산했으며 서명된 요약의 건수 및 최장 132,996µs와 일치했다. 쓰기 정지 상한은 1,318ms였고 주문 일지 저장 p95는 0.59ms였다.

HTTPS API는 서명된 `FAIL`을 HTTP 201로 수락했고, 다른 실행으로 제출한 증거를 거부했다. 실행은 `incomplete`로 남았다. 독립 검산에서 공개키 서명, 원문 지문, 실행·계획 참조와 고객 주문을 대조했다. 로컬 DB·VM·디스크를 모두 회수했고 신규 클라우드 자원은 없었다. 검산 보고서의 SHA-256은 `abe2e4c04aa7920d3db5ae3641b8fff7ba3cb4059964345121cbd8a45d010813`이고, 서명 증거는 `aaf3db4b2fd1767b199a3c8a113a54d712384289788be4b97a84980ac42b597b`다. 이 규모에서 시간 기준을 반복해서 만족하는지와 AWS·GCP 양방향의 같은 서명 경로는 운영 인수에 남아 있다.

Mac에서 네트워크 응답을 모의하고 SQLite 전체 동기화는 실제로 사용해, 같은 이벤트 루프에서 쓰는 방식과 단일 쓰기 스레드 방식을 4ms 간격 900건씩 세 번 비교했다. 쓰기 스레드 적용 시 기한 초과 건수와 최장 시간이 반복마다 달라졌고 p95는 1.576~1.809ms로 기존 1.155~1.328ms보다 늘었다. 두 방식 모두 재접속해서 같은 주문 일지를 읽었다. 이 결과로 기본 실행 구조를 바꾸지 않았다. 임시 주문 일지를 회수했다. 비교 보고서의 SHA-256은 `1b9f9600e6a85234277a77a05c42cc625ad0ac9c05dead5a03ae66e0ee53191c`다.

### 12월 17일 · 최초 전송의 일지 조회와 시간 대조

`a4dbc4ad`부터 같은 트랜잭션에서 주문 의도와 예약을 적을 때 이미 확인한 시계와 생성 시각을 사용해 최초 시도를 기록한다. 최초 시도 전에 예약을 검증하고 전체를 한 번에 커밋한다. 초과 시각과 중복 예약은 거부한다. 같은 시계에서 미리 적어 둔 주문이나 새 주문으로 검증했고, 기존 롤백 저널과 배타적 WAL 모두에서 재접속 대조를 통과했다. 전용 TLS PostgreSQL 프로그램 시험 14개를 통과했고 전용 DB를 회수했다. 실행 보고서 SHA-256은 `463fd7f8511f88ad8e637c3aac859e30ae43812029a86a10688983d7d25e8a3b`다.

Mac SQLite 3.53.1에서 실제 WAL 전체 동기화와 일지 900건을 사용하는 여섯 번의 비교를 했다. 최초 시도 호출에서 삭제한 두 조회에 해당하는 SQLite 가상 명령이 줄어 표본의 전체 명령 수는 205개에서 177개가 됐다. 스레드 CPU 시간은 실행 순서에 따라 편차가 있었다. 별도로 기존 자동 체크포인트 1,000페이지와 4,096페이지를 세 번씩 비교했다. 더 큰 값은 WAL 최댓값을 약 4.15MB에서 약 16.9MB로 늘렸고 최초 저장 시간은 일관되게 개선되지 않았다. 체크포인트 정책은 기존 값을 유지했다. 일지 성능 비교와 체크포인트 비교의 SHA-256은 각각 `14928639d628b1010609b1456deb1a90b029ef132e0a80e0026efb98f95321be`, `4ba28593194460ca34b65116da663e0a8be500ae8feeb79323596866e80421a1`이다. [SQLite WAL 체크포인트](https://sqlite.org/wal.html#ckpt)

한 전용 ARM64 Debian 7 vCPU VM에서 기존 `ec6d1567`과 `a4dbc4ad`를 순서대로 실행했다. 발행기·CPU 배치, 배타적 WAL, 62.5ms 예약 간격과 서명 계약을 맞췄다. 두 실행 모두 3,600건이 처음에 접수됐고, 모두 확정 후 목적지 금액·영수증이 일치했다. 각 서명과 원문을 다시 대조했다.

| 코드 | 최초 전송 기한 초과 | 최장 최초 전송 | 일지 저장 p95 | 쓰기 정지 상한 | 서명 결과 |
| --- | ---: | ---: | ---: | ---: | --- |
| 기존 | 4건 | 148.996ms | 0.50ms | 1,524ms | `FAIL` |
| 조회 감소 | 9건 | 175.746ms | 0.86ms | 1,137ms | `FAIL` |

기존 실행에서 가장 늦은 표본의 일지 저장 경과는 100.769ms였다. 조회 감소 실행의 가장 늦은 표본은 새 TLS 연결을 열었고, 또 다른 표본은 예약 작업 기동까지 156.737ms 걸렸다. 조회 감소 실행의 일지 저장 최댓값은 43.33ms였다. 각 코드를 한 번씩 순서대로 실행한 결과이므로 지연 차이를 조회 수의 영향으로 확정할 수 없다. 두 DB와 전용 VM·디스크를 회수했다. 기존과 조회 감소 검산 및 회수 기록의 SHA-256은 각각 `65490f1270011379d1b0d08ba1ff3be55bb1291085445204840305f18cd05523`, `b06e02632bb101182017654f733951302b7b611ee1e6b3afcaa7efcfa781d70d`, `de293ea0da142d8bb52201515675df449154de43eb8112ea13b02f45380813b8`이다.

`2ede6bd2`는 시험 보고서에 실제 일지와 같은 나노초 시각을 적용한다. 검증기는 고정된 부하 프로필의 간격과 지문을 대조한 뒤 각 주문의 예약과 최초 제출을 다시 묶어 기한 안에 보낸 건수와 최장 시간을 산정한다. 확인한 서명 원문과 같은 실행에서 보고한 수치가 어긋나면 검증을 통과시키지 않는다. 재시도의 전송 기록은 최초 제출을 대신할 수 없다. 앞선 실제 3,600건의 서명된 `FAIL`을 독립 경로로 다시 읽어 동일 실행과 공개키 서명을 확인했고, 기한 충족 3,595건과 최장 132,995,576ns를 재현했다. 검산 SHA-256은 `94a8750eb0fca21f8fb6db63866ccc5baa83ac9fa7d3a04da08c435f1eae1993`이다.

같은 고정본의 새 ARM64 Debian 6 vCPU 시험은 서비스에 CPU 네 개, 발행기 네 개에 CPU 두 개를 배정했다. 62.5ms 계약으로 주문 3,600건을 첫 시도에 접수하고 모두 확정했다. 목적지의 금액과 영수증이 일치했고, 재제출과 상태 조회 실패는 0건이었다. 기한을 충족한 주문은 3,598건, 최장 최초 전송은 99.110262ms였으며 쓰기 정지 상한은 1,404ms였다. 검증기는 고정 프로필과 원본 일지를 대조해 2건 초과를 재계산했고 서명된 `FAIL`에도 같은 2건이 남았다. HTTPS API는 그 결과를 HTTP 201로 수락하고 다른 실행에 재사용한 증거를 거부했다. 실행은 `incomplete`로 남았다.

두 초과 요청은 기존 연결을 사용했고 최초 일지 저장은 각각 0.664ms와 0.454ms였다. 가장 느린 요청은 예약 작업이 43.976ms 늦게 실행되고 그 뒤 전송에 진입하기까지 54.120ms를 더 썼다. 새 CPU 배치를 한 번 시험했으므로 앞선 실행과의 비교로 배치 효과를 확정할 수 없다. 전용 DB·VM·디스크를 회수했으며 신규 과금 자원은 없었다. 검산, 실행, 서명된 영수증과 회수 기록의 SHA-256은 각각 `0a6c51ca351640ff9ec8fdf1b1f36a9128c0a961200a47ea721d656621b2c69f`, `5498bb4c32759f366f911656f2499ebb38505a3248a383c603e14df26228581b`, `d15d956de49ba275436f9244f4c23608f65593d3b811a454f95d8e8459122240`, `e8c18ff4945c2fd66ac0c62184e6ade22282a4c35d50cb870a22a55c6cbbc8ae`다.

`93095664`에서 시험 보고가 예약 기한을 충족했다고 표시하더라도 원본 일지에 초과가 있으면 통과시키지 않는다. 현재 고정본으로 수행한 전용 로컬 TLS PostgreSQL 시험 18개가 통과했다. 250ms 간격 주문 360건 모두 처음 전송과 목적지 대조를 통과했다. 독립 대조 최장 전송은 46.561125ms였고 쓰기 정지 상한은 1,283ms였다. HTTPS API가 서명된 `PASS`를 수락해 실행은 `verified`였으며 전용 DB를 회수했다. 실행 보고서 SHA-256은 `62cc5fe77c318f54ea80a36e70893780c734efb145d9c0773e47c9dbe6aec65c`다.

개인 AWS에서 계정·이미지·새 실행의 시험 표식·EC2 Instance Connect 역할을 읽기 전용으로 재조회했다. 계정과 이미지 조건은 맞고 새 실행의 표식에 연결된 자원은 0개였다. 기존 서비스 연결 역할이 없어 실제 부하의 AWS 준비 판정은 미충족이다. 조회 중 새 클라우드 자원은 생성하지 않았다. 보고서 SHA-256은 `ca10b4bc27471fa6c53c2df72146dfe5985490b8798eb9aea09044c8b230b770`이다.

### 12월 17일 · 전송 준비의 구간 계측과 부하 설정 결속

`1577117a`는 발행기에서 작업을 시작한 시각, HTTP 클라이언트 호출 직전, 최초 TCP 또는 기존 연결의 헤더 전송 시작을 따로 기록한다. 최초 전송 기한을 넘긴 주문은 같은 이벤트 루프 스레드의 Python 가비지 컬렉션과 시간 구간이 겹쳤는지도 남긴다. 겹침 값은 해당 스레드의 구간별 경과 시간이다. 다른 스레드의 처리나 VM 바깥의 실행 지연은 포함 여부를 확인할 수 없다. 보존한 수집 기록보다 오래된 범위는 미확인으로 남긴다. 기한 판정에는 기존과 같이 일지에 동결한 최초 전송 시각을 사용한다. [Python 가비지 컬렉션 콜백](https://docs.python.org/3.13/library/gc.html#gc.callbacks)

같은 고정본의 전용 ARM64 Debian 8 vCPU 시험에서 DB와 서비스에 CPU 네 개, 발행기 네 개에 각 CPU 한 개를 배정했다. 62.5ms 계약에서 주문 3,600건이 모두 첫 시도에 접수됐고 모두 확정돼 목적지 금액·영수증이 일치했다. 상태 조회 실패와 재제출은 0건이었다. 최초 전송 3건이 기한을 넘겼고 최장은 115.727ms였다. 쓰기 정지 상한은 3,997ms였고 같은 실행의 서명은 `FAIL`이었다.

초과한 세 건은 기존 TCP 연결을 사용했다. 세 건 모두 해당 발행기 스레드의 가비지 컬렉션과 겹친 경과 시간이 0ms였다. 최장 지연은 예약 작업이 112.128ms 늦게 기동했고, 이후 HTTP 클라이언트를 호출하기까지 약 1.599ms, 호출 뒤 전송 시작까지 약 1.452ms였다. 같은 발행기의 실행 가능 상태 대기는 전체 시험 동안 누적 112.705ms였다. 누적값에는 개별 지연 원인을 시간대별로 결속하는 정보가 없다. DB·VM·디스크를 회수했다. 독립 검산 SHA-256은 `1ecf3ed23205d4e3c29427b16b037c5f26d61202e3d0ef0b6416ac7563f19d7a`다.

`9fd89294`는 발행기 수, 연결 예열, 상태 조회의 묶음과 초기 지연, 분리 조회 풀, 독립 게이트웨이, CPU 배치를 주문과 같은 부하 지문에 포함한다. 검증기는 시험을 실행할 때 지정한 설정, 실제 실행 보고, 서명이 참조하는 원문의 지문이 일치하는지 확인한다. 앞서 발급된 계약은 해당 계약에 이미 등록된 지문으로 계속 조회한다. 관련 Python 단위 시험 142개와 Ruff를 통과했다.

같은 `9fd89294`와 전용 ARM64 Debian 6 vCPU VM에서 서비스 CPU 네 개와 발행 CPU 두 개를 사용했다. 62.5ms 간격으로 주문 3,600건을 두 번 보냈고, 처음 상태를 조회하기 전에 추가로 기다리는 시간만 62ms에서 125ms로 바꿨다. 두 실행에서 주문 3,600건을 모두 접수·확정하고 목적지의 금액·영수증을 대조했다. 재제출과 상태 조회 실패는 각각 0건이었다.

| 첫 상태 조회 추가 지연 | 최초 전송 초과 | 최장 최초 전송 | 예약부터 완료 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 62ms | 16건 | 354.892ms | 2,114.15ms | 1,539ms | `FAIL` |
| 125ms | 3건 | 120.581ms | 1,226.67ms | 3,195ms | `FAIL` |

검증기에서 두 실행의 전송·CPU·상태 조회 설정과 원문 일지, 서명 결과가 각각 일치했다. 첫 상태 조회 시각이 달라 부하 지문도 각각 `2985bee38aa9275ee75ea2fcff7f8bc7500d8c844b0ca9feaf454c03e43d3162`, `338a249922ad10227d4887de9446579d45e7bb0c9142d4e338c644309ce70871`로 달랐다. 각 조건을 한 번씩 순서대로 실행했으며, 두 실행 모두 전체 시간 조건을 충족하지 못했다. 어느 설정이 안정적으로 지연을 줄이는지는 미확정이다. 전용 DB·VM·디스크를 회수했다. 두 검산과 회수 기록의 SHA-256은 각각 `b88f17811dccf7bc18fcf29c5537897afd091e53d2c835a9d4eac9f68ffa79b9`, `b8b1eb27315280f48a9b3357bb89ad35433f5cf59612314cb68f9a93551332e2`, `35f06184952cfbbd37c9c5a1019edb570224cb06258d3d15053a74ef513cccd9`다.

별도 전용 6 vCPU VM에서 같은 `9fd89294`와 125ms 상태 조회를 사용했다. 시험 VM의 `system.slice`와 `init.scope`를 서비스용 CPU `0–3`에 한정하고 `EffectiveCPUs`를 읽었다. 주문 발행에 쓰는 CPU `4–5`는 그대로 사용했다. 제한은 전용 게스트에서만 적용했고 VM을 회수했다. [systemd CPU 배치 설정](https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html)

같은 62.5ms 부하에서 주문 3,600건이 모두 첫 시도에 접수됐고 이후 확정됐다. 목적지 금액·영수증이 일치했고 재제출과 상태 조회 실패는 0건이었다. 최초 전송은 3,599건이 기한을 지켰다. 최장 106.842274ms인 한 건은 기존 TCP 연결을 사용했다. 기동까지 78.002ms, HTTP 클라이언트 호출부터 전송 시작까지 27.460ms가 걸렸고 일지 저장은 0.554ms였다. 해당 스레드의 가비지 컬렉션 겹침은 0ms였다. 쓰기 정지 상한은 1,070ms였다. 원문 검산과 같은 실행의 서명은 1건 초과를 기록했고 `incomplete`로 남았다. 별도 VM의 단일 반복이므로 CPU 제한의 재현 효과는 미확정이다. 전용 DB·VM·디스크를 회수했다. 검산, 실행 및 회수 기록의 SHA-256은 각각 `9771ebb75849ca2281215db94749e84908fab2e23b5ed17f6f368976b9911530`, `199718b0b20fec20edfb8594989e4331326b09d1ab73dac29dcbea69fc37dfb4`, `11b0280d1890fe8523406406da73412389fb9c586b983262f8a38f6847012dd5`다.

`9fd89294`의 별도 로컬 TLS PostgreSQL 시험 18개가 통과했다. 125ms 상태 조회 지연으로 250ms 간격 주문 360건을 보내 모두 최초 전송 기한과 목적지 대조를 통과했다. 최장 최초 전송은 10.279750ms였고 쓰기 정지 상한은 1,215ms였다. 고정 실행 설정과 서명의 일치를 확인했고 HTTPS API가 서명된 `PASS`를 받아 같은 실행을 `verified`로 표시했다. 전용 DB를 회수했다. 실행 보고서 SHA-256은 `91dede7d910fe1abbee1e6e1ff6a926c066f355a66c784faee902fc32045690c`다.

### 12월 17일 · 밀린 예약 작업의 실행 방식 비교

같은 ARM64 Debian 6 vCPU VM 사양과 PostgreSQL 바이너리에서 두 고정본을 순서대로 시험했다. DB와 서비스는 CPU 네 개, 발행기는 CPU 두 개를 사용했다. 주문 3,600건, 전송 기한 62.5ms, 최초 상태 조회 추가 지연 125ms를 등록했다. 수정본 `3fc7ded5`는 이미 때가 지난 주문을 한 번의 콜백에서 최대 네 건까지 시작했다. 원래 예약 시각과 기한은 유지했고 수정본의 콜백 설정을 서명 대상 부하 지문에 포함했다. 독립 검산에서 이 설정을 제외한 부하 구성, VM 템플릿, 보안 패키지, PostgreSQL 바이너리 지문이 일치했다.

| 고정본 | 최초 전송 기한 초과 | 최장 최초 전송 | 쓰기 정지 상한 | 서명·실행 상태 |
| --- | ---: | ---: | ---: | --- |
| `8dafe601` 기존 예약 | 3건 | 106.556ms | 1,433ms | `FAIL` · `incomplete` |
| `3fc7ded5` 묶음 실행 | 11건 | 173.589ms | 6,741ms | `FAIL` · `incomplete` |

두 실행 모두 전체 주문을 첫 요청에 접수하고 확정했다. 목적지 금액과 영수증이 일치했고 재제출과 실패한 상태 조회는 0건이었다. 독립 검산과 서명 판정의 초과 건수가 각각 일치했다. 수정본에서 기한을 넘긴 11건 중 6건이 새 연결을 열었고 가장 늦은 주문에서 TLS 구간은 144.823ms였다. 두 조건을 한 번씩 순서대로 측정한 결과다. 묶음 실행으로 개선이 확인되지 않아 `3efac67e`에서 기존 예약 방식을 복원했다.

전용 DB·VM·디스크를 회수했으며 클라우드 자원을 만들지 않았다. 독립 비교의 SHA-256은 `43ffda5e4269a28359512c540912636a5fe2d6af7270a2cc764c61d8b45f1a93`다. 기존 방식과 수정본의 서명 영수증 SHA-256은 각각 `41d7ce82b584bb5e952fb0fc829da11d98178057586ee6ba274e250ee0894162`, `7d5a4f2f0ec76a92ace15e37630f5869483e935e4b6eecde5e1cd07166d88666`이다.

### 12월 17일 · 서명에 쓰는 전송 시각으로 구간 기록 대조

기존 방식 재시험의 한 주문에서 원본 일지의 최초 전송 시간과 발행기 구간 시간의 합이 약 53.5ms 차이 났다. 같은 콜백에서 본문 전송 완료 시각을 두 번 읽고 있었다. 두 읽기 사이에 시각 차이를 넣은 회귀 시험이 기존 코드에서 실패했다. `6c855818`은 최초 본문 전송 완료 때 일지에 넣는 시각을 한 번 채집하고 진단 구간도 그 시각으로 계산한다. 재전송 기록과 동일 실행 서명은 기존 계약대로 처리한다. 통합 시험은 모든 계측 주문에서 합계와 원본 일지 시각을 1µs 이내로 대조한다.

기존 예약 방식을 복원한 `3efac67e`의 독립 로컬 TLS PostgreSQL 시험 18개가 통과했다. 주문 360건 모두 250ms 기한과 목적지 대조를 통과했다. 최장 최초 전송은 18.421ms, 쓰기 정지 상한은 1,198ms였다. 같은 실행의 서명은 `PASS`이고 HTTPS로 게시한 실행은 `verified`였다. 전용 DB를 회수했다. 독립 검산과 실행 보고서의 SHA-256은 각각 `27206bf95f0b0998402cd4931cccd6ca503082c2b18a5dc28db8422ee842b534`, `55b60d9b1037135ba9835b180481f97bc2bc21fc9ab698665431c418f9d60c17`이다.

같은 `3efac67e`의 전용 6 vCPU ARM64 Debian VM에서 기존 예약 설정으로 주문 3,600건을 재시험했다. 18개 시험이 통과했고 주문을 모두 최초 시도에 접수·확정했다. 목적지 금액과 영수증이 일치했고 재제출과 상태 조회 실패는 0건이었다. 62.5ms 기한은 3,598건이 지켰다. 쓰기 정지 상한은 1,279ms다. 원문에서 재계산한 초과 2건을 같은 실행의 서명이 `FAIL`로 기록했고 HTTPS에 저장된 실행은 `incomplete`다.

두 초과 요청 모두 최초 전송 중 새 TCP 연결이 관측되지 않았다. 최장 최초 전송 81.153ms에는 예약 콜백까지의 75.568ms가 포함됐다. 다른 요청은 68.171ms였고, 실행 시작 이후 본문 전송 완료를 기록하기까지 64.593ms였다. 두 구간 모두 해당 발행기 스레드의 Python 가비지 컬렉션 겹침은 0ms였다. 이 계측만으로 VM 스케줄러·네트워크·다른 프로세스 중 어느 것이 원인인지는 확정할 수 없다.

전용 DB·VM·디스크를 회수했고 새 과금 자원은 없었다. 독립 검산, 서명된 영수증, 실행 및 회수 기록의 SHA-256은 각각 `54504b80c1a332d991a80e1f1181503a0f7eb8a49b3790b9b198d6ea941a6165`, `838a0f2195777d0ad7247381ba4f98d40ae9378fbe24db182455ba50af2afe1b`, `5690602408e0e19d0d875c136ac7a71af8b67ee99fb2cb887237b7c3b797abaf`, `5e05f287991a8cbc316d65b2d51f93231bacc8323c75f5ea1d97ad530f92eabf`다.

### 12월 17일 · 발행기마다 가상 CPU를 배정한 지속 부하

`92c6f9a1`의 전용 ARM64 Debian 8 vCPU VM은 서비스와 게스트 `system.slice`·`init.scope`를 CPU 0–3, 발행기 네 개를 각각 CPU 4–7에 배정했다. 시험기의 `--reserve-intake-client-cpus 4` 설정과 게스트에서 읽은 CPU 배치를 확인했다. 호스트 물리 CPU의 전용 사용 여부는 미확인이다. 발행 간격 62.5ms, 첫 상태 조회의 추가 지연 125ms, 독립 TLS 접수 경로, 배타적 WAL 조건으로 주문 3,600건을 시험했다.

모든 주문이 최초 시도에 접수됐고 목적지에서 금액·영수증을 대조했다. 재제출과 상태 조회 실패는 각각 0건이었다. 기한 초과는 2건, 최장 최초 전송은 79.428ms, 쓰기 정지 관측 상한은 2,273ms였다. 새 TCP 연결은 두 초과 건에서 관측되지 않았다. 가장 늦은 건에서 예약 콜백까지 59.663ms, 일지 저장에 13.600ms가 걸렸고 일지 저장의 해당 스레드 CPU 시간은 13.577ms였다. 18개 기능 시험이 통과했고 증거를 독립 검산해 동일 실행의 서명된 `FAIL`과 `incomplete`를 확인했다. 전용 DB·VM·디스크를 회수했다. 독립 검산과 회수 기록의 SHA-256은 `4a0f88575c94435a00c276362991b9e23dc60a9e6bb5b6997e6b0bc010f67bd1`, `bcea990a91ec65af3968c857b9d36f24f52d9ca957be2a9b30a73c4ef8351ee1`이다.

`fa2a6128`은 최초 HTTPS 요청의 헤더 전송, 헤더 완료부터 본문 시작까지, 본문 전송을 따로 계측한다. 시험은 세 구간의 합을 종전의 헤더 시작부터 본문 완료까지의 값과 1µs 이내로 맞춘다. HTTP/1.1·HTTP/2 추적 이벤트를 단위 시험에 포함했고 서명에 사용하는 최초 전송 시각의 기록 방식은 유지했다.

두 번째 전용 8 vCPU VM에서 `fa2a6128`을 실행했다. 앞선 시험과 VM 템플릿, PostgreSQL 바이너리, 보안 패키지, 부하 지문을 대조했다. 헤더 전송 p95는 0.42ms, 헤더 완료부터 본문 시작까지는 0.01ms, 본문 전송은 0.18ms였다. 각 구간을 3,600건에서 확인했다. 모든 주문이 최초 시도에 접수·확정됐고 목적지 금액·영수증이 일치했다. 재제출과 상태 조회 실패는 0건이었다. 18개 기능 시험을 통과했다. 최초 전송 기한은 3건이 초과했고, 최장은 72.290ms, 쓰기 정지 관측 상한은 1,208ms였다. 원문 검산과 같은 실행의 서명된 `FAIL`이 일치했다.

기한을 넘긴 세 요청 모두 새 TCP 연결이 관측되지 않았으며 헤더 시작부터 본문 완료까지 2ms 미만이었다. 최장 요청은 일지 저장에 30.502ms, HTTP 클라이언트 호출에서 전송 시작까지 27.461ms를 썼다. 나머지 두 건의 예약 콜백은 각각 57.020ms, 50.062ms 늦었다. 이번 계측으로 각 지연의 원인을 특정 자원에 귀속할 수는 없다.

두 번째 VM과 디스크, 전용 DB를 모두 회수했다. 두 실험에서 신규 클라우드 자원은 없었다. 두 번째 실행의 독립 검산, 전송 구간 검산, 서명 영수증, 회수 기록 SHA-256은 각각 `b4bc685e5d5ff6c77f37e4cf8e4a43e71dcb6c6c07d90721dd15778931659869`, `663629c260fd2adfd7546da32ce16a974ee0f80c410051118d3a64186f218ff8`, `75a4877261b62896293f90782895eecedeed6b71772414a24060ad4dffdd245b`, `2725d95470c8064736b8f5e251c5d1102a5cc789af09380a4d5f7d760031af71`이다.

### 12월 17일 · 주문 일지의 중복 조회 감소

`787d56aa`는 요청을 조회할 때 읽은 시계 식별자를 최초 접수 기록에 재사용한다. 이전 시도 유무와 중복 접수 방지는 계속 확인한다. 응답 기록에서는 해당 시도와 주문을 한 번에 읽고 고객·멱등 키·금액·응답 유형을 대조한다. 기존 테이블과 서명 자료 구조를 유지했다. 최초 요청을 보내기 전에 저장하는 트랜잭션과 SQLite `synchronous=FULL`도 유지했다.

Mac의 SQLite 3.53.1에서 전체 동기화와 전용 WAL을 사용해 기존 코드와 수정본을 각 세 번 시험했다. 한 시험은 합성 주문 900건, 접수 기록 900건, 접수·확정 응답 기록 1,800건을 사용했다. 별도 실행에서 세어 본 SQLite 가상 명령의 중앙값은 접수 기록이 177개에서 171개, 응답 기록이 81.5개에서 69.5개로 줄었다. 측정한 세 쌍 모두에서 접수 기록과 응답 기록의 스레드 CPU 시간 중앙값이 줄었고, 벽시계 p95는 세 쌍 중 두 쌍에서 줄었다. 이 시험은 일지 입출력만 사용했다. 비교 보고서 SHA-256은 `e2eb3b4c71e70a7d5286f5e7f1ce901208ac7cbde56048ec8337b32c40f33f50`이다.

기존 코드에서 만든 SQLite 파일을 수정본으로 열어 동일한 원문을 읽고 새 주문을 추가했다. 이전 시계의 최초 접수를 같은 주문에 다시 기록하는 시도는 거부했다. 관련 단위 시험 144개를 통과했고 임시 일지 파일을 회수했다. 파일 호환성 검산의 SHA-256은 `689ec0b0b1b89505efafc8fefc8ff2c7c8878d5b21300cd24285dd21f710f3b4`다.

위와 같은 ARM64 Debian 8 vCPU VM 사양에서 두 고정본으로 시험마다 주문 3,600건을 보냈다. 발행 간격과 기한은 62.5ms, 첫 상태 조회의 추가 지연은 125ms다. 독립 검산에서 부하 지문, VM 템플릿, PostgreSQL 바이너리, 보안 패키지가 일치했다. 세 실행 모두 주문 전체를 최초 시도에 접수·확정하고 목적지의 금액과 영수증을 대조했다. 재제출과 상태 조회 실패는 0건이었다.

| 고정본 | 최초 전송 초과 | 최장 최초 전송 | 예약부터 확정 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| `787d56aa` 수정본 1회 | 11건 | 192.552ms | 5,089.41ms | 1,833ms | `FAIL` |
| `5481cd9f` 기존 코드 재시험 | 6건 | 161.706ms | 1,193.84ms | 3,431ms | `FAIL` |
| `787d56aa` 수정본 2회 | 0건 | 34.992ms | 1,192.55ms | 2,508ms | `PASS` |

수정본 첫 실행의 최장 요청은 일지 저장에 0.983ms, 새 TLS 연결 구간에 184.258ms를 썼다. 기존 코드 재시험의 최장 표본에서는 새 TCP 연결이 관측되지 않았고 예약 콜백까지 56.327ms가 걸렸다. 이 결과는 각 지연을 포함한 실제 실행의 결과이며 코드 변경과 운영 지연의 인과를 확정하지 않는다. 각 전용 DB·VM·디스크를 회수했고 신규 과금 자원은 없다. 수정본 첫 실행과 기존 코드 재시험의 독립 검산 SHA-256은 각각 `e1797ddf0fef0215b713c0032061ca156e11f00de8781b99061f84f78ac7da94`, `8e120347cc5706b00bc2d6d3bc51aeb792b6b88a22390c13fa2c13b032130482`다.

수정본 두 번째 실행은 출발지 쓰기 차단 중에도 주문을 접수했고 동일 실행의 등록 예산을 충족했다. API가 게시한 서명 판정은 `PASS`, 실행 상태는 `verified`다. 독립 검산에서 3,600건의 최초 전송과 목적지 대조, 서명 본문과 실제 등록 지문을 확인했다. 첫 실행과 편차가 있어 지속 부하 개선의 재현성은 미확정이다. 일지의 조회 감소와 기존 파일 호환성이 확인된 수정본은 유지했다. 두 번째 실행의 독립 검산·전송 구간 검산·서명 영수증·회수 기록 SHA-256은 각각 `75bb10c6b1d0e7e66f099fa90bc6d0a9ef501fd6ee03bf1890f089cc6feeebf3`, `21e8bb3140a5cfc26b7f7135099572b3bbfaa9198bfd7b45a017e7e1ec4bdbcf`, `82958a5fb2fe6b2dadd49b12d53d9986ace4522612455babfe9ec985a3151e79`, `8a0fc16b70190fd728ebb5d1690b87ae82b3bb5a5684492c1b70b14b8569d409`다.

세 번째 실행은 동일한 `787d56aa`, VM 템플릿, PostgreSQL 바이너리, 보안 패키지와 부하 지문으로 재검증했다. 주문 3,600건을 모두 최초 시도에 접수·확정했고 목적지의 금액·영수증이 일치했다. 최초 전송 기한 초과는 4건, 최장 최초 전송은 123.912ms, 예약부터 확정까지의 p95는 1,206.31ms, 쓰기 정지 상한은 1,874ms였다. 18개 기능 시험을 통과했다. 시간 기준을 적용한 같은 실행의 서명 판정은 `FAIL`이고 실행 상태는 `incomplete`였다. 기한을 넘긴 요청에는 새 TCP 연결을 사용한 표본과 예약 콜백이 80.831ms 늦게 깨어난 표본이 모두 있었다. 전용 DB·VM·디스크를 회수했고 클라우드 자원은 만들지 않았다. 독립 검산·전송 구간 검산·서명 영수증·회수 기록의 SHA-256은 각각 `5c308e0d6ef4952ad966f7160355c1b6a8945624bfe4a3bd6b89026ca3d95217`, `5e948d097b5343c05964db23f84e7ea80382ee332d9fa6a55e0bae6546bc6354`, `44065b2f5a09356c295d69edb7105e1078af5961f5797de61acf7cecb0522142`, `2d4f84ab5d119aff50886f2f101da48db3fe21a39d2c0228474f1ad6aaf6b8c3`이다.

### 12월 17일 · 개인 AWS·GCP 준비 상태 확인

검토한 개인 GCP 프로젝트의 번호가 읽기 응답과 일치했다. 프로젝트를 지정하면 GCP의 프로젝트·API·고정 이미지·시험 이름 조건을 읽어 준비 상태를 확인했다. AWS 계정·이미지·시험 자원 읽기는 성공했지만 해당 계정의 EC2 Instance Connect 서비스 연결 역할이 없어 준비 상태는 미충족이다.

`9aee54b8`은 개인 GCP 프로젝트를 지정하지 않았을 때 `gcp_personal_project_required`를 남긴다. 프로젝트 미지정과 검토한 개인 프로젝트 지정 상태를 실제 읽기 경로에서 각각 확인했다. AWS 판정은 두 조건에서 같았다. 이 기록은 교차 클라우드 부하를 시작하기 전의 점검이다. 시험 자원을 만들거나 권한을 적용하지 않았다. 새 점검 원문의 SHA-256은 `2fa7c231dbd9c21ca3de4da0449751b3a248049717d33bf8da2456edc9c65bc1`이다.

### 12월 17일 · 현재 브라우저에서 이전·복귀·안전 정지 재검증

`396ed93b`에서 Chromium, Keycloak, HAProxy와 세 개의 독립 로컬 TLS PostgreSQL 프로세스로 세 사례를 실행했다. 세 사례에서 등록한 이전 계획의 화면, 실시간 갱신 재연결, 워커 계측 표시를 확인했다. 시험용 보안 및 환경 신뢰 값은 통제된 로컬 입력을 사용했다.

| 사례 | 확인한 서비스 동작 | 관측한 결과 |
| --- | --- | --- |
| 정상 이전 | 쓰기를 받는 동안 TLS 논리 복제. 쓰기 정지 중 `202`로 접수한 주문을 목적지에서 확정하고 안정화 | 논리 주문 6건 확정. 경로 확인까지 쓰기 정지 상한 1,367.505ms |
| 출발지 복귀 | 목적지에서 받은 신규 주문을 별도 승인한 복귀 뒤 출발지에서 대조. 복귀 도중 접수한 주문도 출발지에서 한 번 확정 | 논리 주문 7건 확정. 경로 확인까지 상한은 정방향 1,164.810ms, 복귀 1,338.659ms |
| 실행 불명확 | 복사 직후 실행기를 중단하고 보안 보류를 등록. 후속 실행기는 복사를 다시 적용하지 않았다 | 경로는 출발지를 유지했다. 신규 직접 쓰기는 `503`으로 거부되고 접수한 주문은 확정 대기 상태였다 |

정상·복귀 두 사례의 정지 구간에는 신규 직접 주문을 거부한 응답이 각각 한 건 있었다. 시작한 세 시험을 모두 통과했고 전송 실패는 없었다. 각 시험의 DB·Keycloak 컨테이너·Docker 네트워크를 정리했고, 정상 이전과 복귀 시험에서 사용한 논리 복제 자원도 회수했다. 시험 입력은 합성 주문이며 고객 운영 자격은 발급하지 않았다. 정상 이전·복귀·불명확 실행의 보고서 SHA-256은 각각 `57d54f676062354a5318182d14128fd6d844ff4d2bdd221f1d5a1e4c9e0687bd`, `41b2ed7003836fe0deaa186f3ab25a5f2aa1f0a1fc97cf9c9ccc344ce55c75d1`, `218b42f267d3781395c19706f69ccccbe8304c3dc2bae3730041c430da327ae5`다.

### 12월 17–18일 · 최초 요청의 HTTPS 연결 배치 비교

`b29b97e3`은 부하 시험에서 `--single-intake-writer-connection`을 선택하면 발행기마다 요청 연결 한 개를 사용한다. 주문 상태를 읽는 클라이언트의 연결은 별도다. 주어진 최초 전송 시각과 간격은 유지하며, 발행기가 기존 연결을 기다린 시간도 그대로 기한에 포함한다. 검증기가 각 발행기의 연결 한도와 서명에 등록한 부하 설정을 대조한다.

기준 실행은 `1260ebb3`과 전용 ARM64 Debian 8 vCPU VM을 사용했다. 발행기 네 개에 각각 가상 CPU 한 개를 배정하고, 발행기마다 최대 네 개의 쓰기 연결을 사용했다. 연결 하나를 미리 열어 둔 뒤 62.5ms 간격과 동일한 기한으로 주문 3,600건을 보냈다. 모든 주문을 최초 접수·확정했고 목적지의 금액과 영수증이 일치했다. 새 TCP 연결이 관측된 최초 요청은 네 건이었고 그중 한 건이 기한을 넘었다. 전체 기한 초과는 여섯 건이고 같은 실행의 서명은 `FAIL`이다. 쓰기 정지 상한은 3,381ms였다. 전용 DB·VM·디스크를 회수했다. 독립 검산 SHA-256은 `26f6515350df21f4db830f24ea1c99d27b8aa10ea343cc2181f36f7bf2c1c0e7`이다.

`b29b97e3`에서 발행기마다 연결 한 개를 허용했다. 기준 실행과 VM 템플릿, PostgreSQL 바이너리, 보안 패키지 지문이 일치했다. 서명 부하 설정은 발행기 연결 한도만 달랐다. 최초 요청에서 새 TCP 연결은 관측되지 않았고, 3,600건을 최초 접수·확정했다. 목적지 금액과 영수증이 일치했으며 재제출·상태 조회 실패는 0건이었다. 18개 기능 시험을 통과했고, 기한을 넘긴 2건 때문에 서명 판정은 `FAIL`이었다.

가장 늦은 요청은 최초 전송까지 88.479ms, 그중 HTTP 클라이언트 호출에서 전송 시작까지 80.340ms를 사용했다. 다른 요청의 예약 콜백은 74.777ms 늦었다. 두 실행에서 발생한 지연을 연결 한도 변경의 효과만으로 설명할 수는 없다. DB·VM·디스크를 회수했고 신규 클라우드 자원은 없다. 첫 독립 비교, 서명 영수증, 회수 기록의 SHA-256은 각각 `e431b639a328060abbe2b86a826d9702365008e636f36dcfaf7b60860528f02c`, `8e2b3228c7e9c09dab58d9b226e830365fbd956f5bcd4f1eb6d2c9a93336cc18`, `063279003868179ffd699fc4a58fdfde7a9af0fa95063f4aabfde90ae761b253`이다.

같은 `b29b97e3`과 같은 서명 부하 지문으로 연결 한 개 조건을 반복했다. 새 TCP 연결은 두 실행 모두에서 0건이었고 최초 전송 기한 초과는 각각 2건이었다. 세 실행에서 주문 3,600건은 모두 최초 시도에 접수돼 확정됐고 목적지 금액과 영수증이 일치했다. 재제출과 상태 조회 실패는 0건이었다.

| 발행기마다 허용한 연결 | 최초 전송 중 새 TCP | 기한 초과 | 클라이언트 호출부터 전송 시작 p95 | 예약부터 확정 p95 | 쓰기 정지 상한 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 네 개 · 기준 | 4건 | 6건 | 1.84ms | 5,344.12ms | 3,381ms |
| 한 개 · 첫 실행 | 0건 | 2건 | 0.66ms | 1,184.15ms | 1,346ms |
| 한 개 · 반복 | 0건 | 2건 | 1.22ms | 1,201.17ms | 1,514ms |

반복 실행의 최장 최초 전송은 78.033ms였다. 이 요청의 예약 콜백은 59.637ms 늦었고, 일지 저장은 10.671ms였다. 다른 초과 요청에서는 헤더 전송 구간에 30.703ms를 썼다. 두 연결 한 개 실행의 같은 실행 서명은 모두 `FAIL`이었고 검증 상태는 `incomplete`였다. 이 조건은 검증기의 선택 옵션으로 유지한다. 반복 실행의 DB·VM·디스크를 회수했다. 독립 검산·비교·서명 영수증·회수 기록 SHA-256은 각각 `348c4306465a129b8cc0eaf79b177267aca85bb5f35ab64a658147c8f5e3f169`, `e84b197a284f8b834ce25f40029f9d0ada03503880a68a80fa598b4c2d9fdf3d`, `6f68829bf9a95ad08723fa545dc4765162ed7c8c58bc1fe60e173cde09578e65`, `fd2475e7b1aa971890a2f5d9ce6940f16287cd6d070b33664d9131c4feef8918`이다.

### 12월 18일 · 동시 발행 요청과 응답 구간 확인

`5df3ad0f`은 각 최초 주문을 발행할 때 같은 발행기에서 호출 중인 다른 주문 요청의 개수와 응답 헤더 도착까지의 시간을 기록한다. 동시에 다른 요청이 있는 동안에도 다음 주문의 예약 시각을 지킬 수 있는 동작을 단위 시험으로 확인했다. 계측은 HTTP 클라이언트의 진행 중인 호출을 센다. 최초 전송 시각의 서명과 판정은 주문 일지의 기록을 사용한다.

이전과 같은 전용 ARM64 Debian 8 vCPU VM 사양과 발행기당 연결 한 개로 3,600건을 시험했다. 첫 상태 조회의 추가 대기는 125ms다. 전체 주문이 첫 시도에 접수·확정됐고 목적지 데이터와 일치했다. 응답 헤더 구간은 3,600건에서 측정했고 p95는 15.27ms, 최장은 128.46ms였다. 최초 전송 5건이 62.5ms를 초과했다. 처음 요청하는 순간 같은 발행기에서 다른 요청이 진행 중이었던 표본은 0건이었다. 한 초과 건은 예약 콜백이 61.369ms 늦었고, 다른 건은 HTTP 클라이언트 호출부터 전송 시작까지 64.726ms였다. 쓰기 정지 상한은 1,311ms였으며 같은 실행의 서명 판정은 `FAIL`이었다.

전용 DB·VM·디스크를 회수했고 신규 클라우드 자원을 만들지 않았다. 독립 검산, 구간 검산과 서명 영수증의 SHA-256은 각각 `e21e19cdc47338c4ce618500a956f782219b9e94ccad3dcd26379c276ae5c269`, `e1246eeb6f95028496036469724b74c35287b04585fc6c5f62891d3149c7e41d`, `5c9eb5a34d68ad752a5232f66efce25f02ccb4b16e7472f95e9ed4ed7533190e`이다.

첫 상태 조회의 추가 대기만 188ms로 바꿔 비교했다. 같은 코드·VM 템플릿·PostgreSQL 바이너리·보안 패키지에서 발행 간격과 최초 전송 기한은 62.5ms, 발행기당 HTTPS 연결은 한 개다. 상태 조회 대기값은 각 실행의 부하 지문과 서명에 기록했다. 두 실행에서 주문 3,600건을 최초 접수·확정했고 목적지의 금액·영수증이 일치했다. 재제출과 상태 조회 실패는 0건이었다.

| 첫 상태 조회 추가 대기 | 최초 전송 기한 초과 | 최장 최초 전송 | 확정 시간 p95 | 상태 조회 요청 수 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 125ms | 5건 | 80.330ms | 1,196.60ms | 3,619건 | `FAIL` |
| 188ms | 1건 | 65.168ms | 1,246.37ms | 3,612건 | `FAIL` |
| 188ms · 반복 | 0건 | 41.675ms | 1,248.82ms | 3,607건 | `PASS` |

첫 188ms 실행의 최장 요청은 예약 콜백까지 52.132ms, HTTP 클라이언트 호출부터 전송 시작까지 10.864ms를 썼다. 다른 발행 요청의 겹침은 세 실행에서 0건이었다. 전용 DB·VM·디스크를 회수했다. 첫 독립 비교와 첫 188ms 실행의 회수 기록 SHA-256은 각각 `b4fba9b7731c3ba3e0a0fb27197f68c7db6e3f13535418dc3dba148a087db1c1`, `205003ff71f09b7a0f8719c9b6034ea5237d64936c626be6aa074aca37b24be6`이다.

반복 시험은 첫 188ms 실행과 같은 부하 지문을 사용했다. 주문 3,600건의 최초 전송·확정 시각과 목적지 데이터를 독립 대조했다. 새 TCP 연결은 관측되지 않았고 쓰기 정지 상한은 1,309ms였다. 18개 기능 시험을 통과했고, 같은 실행의 서명 `PASS`가 HTTPS에 게시되어 `verified`가 기록됐다. 새 과금 자원을 만들지 않았다. 두 실행의 시간 판정과 확정 시간 차이는 해당 VM과 합성 부하에서 측정했다. 반복 실행의 독립 검산·조건 비교·서명 영수증·회수 기록 SHA-256은 각각 `29868abceaf10ea0374b7e1f27cd2bd35acbcec082b8e355bfcd1fb380ea60cd`, `4a98ef74a87ff5d1efe52d230773fa4a360c9a3bf03b6ecd4fee804ce8d34290`, `6d18a0e66e452d45b6e41dde7b01a35fdc6bf73ff878c5d279516110513d3aff`, `7409e2056cf5102673c8364114b3134467bdc7348737373ba68cc020d5082a5d`이다.

같은 `5df3ad0f`와 같은 188ms 부하 지문으로 세 번째 시험을 실행했다. 주문 3,600건의 최초 접수·확정과 목적지 금액·영수증이 일치했다. 18개 기능 시험을 통과했으며 새 TCP 연결은 관측되지 않았다. 최초 전송 기한을 넘긴 주문은 118건이었다. 최장 732.440ms, 확정 시간 p95 5,822.67ms, 쓰기 정지 상한 1,902ms가 기록됐다. 같은 실행의 서명은 `FAIL`이고 검증 상태는 `incomplete`다.

기한 초과 118건 중 108건은 최초 HTTP 호출 당시 같은 발행기의 앞선 쓰기 호출이 진행 중이었다. 두 번째 실행에서 10.52ms였던 응답 헤더 대기 p95는 87.85ms였다. 상태 조회 요청은 3,607건에서 4,551건으로 늘었다. 연결 재사용이 유지돼도 응답 지연이 길어지면 발행기 연결 하나에서 후속 전송이 밀릴 수 있다. 이 관측만으로 응답 지연의 원인은 확정하지 않았다. 188ms 설정은 현재 반복 인수 기준을 충족하지 못했다.

전용 DB·VM·디스크 회수를 확인했다. 새 과금 자원을 만들지 않았다. 독립 검산, 조건 비교, 서명 영수증, 회수 기록 SHA-256은 각각 `fad46209b7ff99ac381f7eade829d0a846ebda165e18fa81935ad131518e32a1`, `d3b356d5e52cde705bee61e98aa8def577579589a392f08171bf0188d1e7e2a0`, `105a5f993f23cd25e93e134662c0019ae1f618fa6b179396b30463cd303cb032`, `7b47d9fa75294ad9c1922dde26514092f41ac66814d66975ee0e9f9dd8fd0a13`이다.

### 12월 18일 · 발행기 연결 네 개를 요청 전에 확립

`2d763aad`는 `--prewarm-intake-writers`와 `--prewarm-intake-writer-pool`을 함께 지정하면 부하 시작 전에 발행기의 HTTPS 연결을 모두 확립한다. 각 응답을 열린 상태로 유지하면서 새 TLS 연결에서 정상 상태를 응답한 것을 확인한다. 다른 연결을 재사용하거나 서버가 연결 종료를 알리면 실행을 시작하지 않는다. 기존 옵션은 발행기당 연결 한 개를 확인한다. 검증기가 새 옵션과 연결 한도를 같은 이전 실행의 부하 지문에 등록하고 실행 보고와 대조한다.

ARM64 Debian 8 vCPU, PostgreSQL 바이너리, 보안 패키지, 첫 상태 조회 추가 대기 188ms 및 최초 전송 기한 62.5ms를 유지했다. 발행기 네 개에서 각각 TLS 연결 네 개를 준비했다. 주문 3,600건을 첫 시도에 접수·확정했고, 목적지 금액·영수증이 일치했다. 18개 기능 시험을 통과했다. 재제출과 상태 조회 실패는 0건이었다.

| 조건 | 새 TCP 연결이 관측된 최초 전송 | 최초 전송 기한 초과 | 응답 헤더 대기 p95 | 확정 시간 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 한 개 · 기준 세 번째 실행 | 0건 | 118건 | 87.85ms | 5,822.67ms | 1,902ms | `FAIL` |
| 네 개 · 첫 실행 | 0건 | 1건 | 5.84ms | 1,244.13ms | 1,319ms | `FAIL` |
| 네 개 · 반복 실행 | 0건 | 0건 | 6.55ms | 1,244.54ms | 1,319ms | `PASS` |

네 개 조건에서도 한 건이 등록 기한을 초과했다. 이 요청은 예약 시각에서 콜백까지 22.310ms, HTTP 클라이언트 호출부터 전송 시작까지 43.100ms를 사용했으며 총 66.282ms였다. 최초 호출 시 진행 중인 다른 쓰기는 없었다. 응답 헤더 대기 자체가 함께 낮아져 이 차이를 연결 수 변경의 효과로 단정할 수 없다. 실행 서명은 `FAIL`이고 검증 상태는 `incomplete`다.

DB·VM·디스크를 회수했다. 독립 검산, 조건 비교, 서명 영수증, 회수 기록 SHA-256은 각각 `1b95be43d03d012494dbc708b84360bfda14b8212fb3cc3a7ffab82139bbbf09`, `8973ca1b1e9e603e6d883140e0d8648265d5a0f9fee60cd548a0d5f6fbedea13`, `1f2d2f293937c6ac096cc359a181d959b53e1512d8f1bfab43ce49c6ff32e45e`, `9cdb026aa7735458ba2623898af09c802b005736d1b4b363fecc4e68c4661b68`이다.

네 개 조건을 같은 `2d763aad`와 부하 지문으로 반복했다. 주문 3,600건을 처음에 접수해 모두 확정했고 목적지 금액·영수증이 일치했다. 가장 늦은 최초 전송은 50.461ms였다. 새 TCP 연결, 재제출, 상태 조회 실패는 모두 0건이었고 18개 기능 시험을 통과했다. 원문과 서명을 검산해 같은 실행이 `PASS` 및 `verified`로 남았음을 확인했다. 두 번 중 한 번이 등록 기한을 충족했다. 이 설정은 반복 인수에 계속 사용한다.

반복 실행의 전용 DB·VM·디스크를 회수했다. 이번 두 실행에서 새 과금 자원은 만들지 않았다. 반복 실행 독립 검산, 조건 비교, 서명 영수증, 회수 기록 SHA-256은 각각 `52877f45fb4ade11be14c144317989deee758415093bc561de98e664c0279e5c`, `846afe50f125dcca7062176c1327bd919174ba80e6e4396705c1bef3f6609ea0`, `ffeeeec45242285040e6d7d35574ea5918806c507c121fb7d56293931d6f1675`, `d938a3d8f9f60e61659c13b9099ede801f99d7bb79e7fe45771e3d81d0ed8125`이다.

### 12월 18일 · 주문 일지 쓰기와 발행기 CPU 분리

`18ec8291`의 `--offload-intake-journal`은 발행기마다 전용 스레드에서 SQLite에 쓴다. 최초 제출 전에 주문 의도와 시도를 하나의 트랜잭션으로 확정한다. 본문 전송 완료는 발행기의 단조 시계에서 바로 채집하고 같은 응답과 함께 원장에 저장한다. 등록된 최초 전송 기한, 원장 전체 동기화, 목적지 주문과 영수증 대조 규칙을 유지했다. 단위 시험은 일지 스레드가 대기 중일 때 이벤트 루프가 계속 실행되고, 실제 제출에 이르렀을 때 별도 SQLite 연결에서 의도와 시도 기록이 보이는 것을 확인했다.

같은 ARM64 Debian 8 vCPU, PostgreSQL 바이너리, 보안 패키지, 발행기별 TLS 연결 네 개, 첫 상태 조회 추가 지연 188ms, 발행 간격과 기한 62.5ms로 각각 3,600건을 실행했다. `18ec8291`의 두 시험은 일지 스레드 사용만 달랐다. 주문은 모두 최초 시도에서 접수·확정됐고 목적지 금액·영수증이 일치했다. 재제출과 상태 조회 실패는 0건이었다.

| 조건 | 최초 전송 기한 초과 | 최장 최초 전송 | 최초 일지 저장 p95 | 확정 시간 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 이벤트 루프가 일지 쓰기 | 3건 | 79.245ms | 0.48ms | 1,252.32ms | 1,838ms | `FAIL` |
| 같은 CPU에서 일지 스레드 실행 | 3건 | 103.691ms | 0.72ms | 1,249.69ms | 1,596ms | `FAIL` |
| 서비스 CPU에서 일지 스레드 실행 | 0건 | 54.580ms | 0.52ms | 1,243.85ms | 1,252ms | `PASS` |
| 서비스 CPU에서 일지 스레드 실행 · 반복 | 9건 | 142.327ms | 1.32ms | 1,269.71ms | 2,041ms | `FAIL` |

같은 CPU에서 일지 스레드를 실행했을 때 가장 늦은 요청은 예약 콜백까지 68.148ms, 일지 기록 대기까지 32.984ms를 사용했다. 발행기별 이벤트 루프 스레드의 Linux 실행 대기 누적은 441.2~454.1ms였다. 두 시험에서 최초 전송 중 새 TCP 연결과 같은 발행기의 진행 중 쓰기 겹침은 0건이었다.

각 시험의 기능 검사 18개를 통과했고 VM·디스크·DB는 회수했다. 스레드 사용 실행 독립 검산과 정리 보고서 SHA-256은 각각 `115ac9de8db3bfd2751dd1e040e22705617d1f6c0c0578c8c78279fbbaa77b7f`, `5a5b28e8c6a6cc1d70772d305de054081d9d03166ee62bf84447291a2a4cd801`이다. 대조 실행 독립 검산과 정리 보고서 SHA-256은 각각 `15bda142b382cc54e4001c2ac52bb4b39477170c9da59088006ea41bb195c74f`, `940c0be0ac410b7fb2ea68a60ba2641e6d46f11d2fe4ca776d8ed1c0c5a5fb54`다.

`a1727ce9`에서는 발행기 CPU 예약을 적용한 동안 일지 스레드를 서비스 CPU 0–3에서 실행했다. 발행기 네 개의 이벤트 루프는 각각 CPU 4–7에 그대로 두었다. 부하 전후 실제 스레드의 CPU 집합을 읽고 등록값과 일치할 때만 결과를 수용했다. 발행기별 Linux 실행 대기 누적은 3.7~9.8ms였고 HTTP 호출부터 전송 시작까지는 최장 4.60ms였다. 일지 쓰기 완료를 기다린 최장 시간은 39.99ms였다. 모든 주문이 기한 안에 전송·접수됐고 목적지 데이터와 일치했다. 서명 결과 `PASS`와 같은 실행 상태 `verified`를 검산했다. VM·디스크·DB를 회수했다.

CPU를 분리한 시험의 독립 검산, 세 조건 비교, 서명 영수증, 정리 보고서 SHA-256은 각각 `e7d201232ee8c30c77084ad3840defdf25efad5b6fa1b4908b17b1eae64912a2`, `1f2f33854cca385c813696f676d7eee8efc292b2cd44e81beaa733c09de7ef1b`, `ab9f15e8b2cae1d6dd3a2e316e77ebab9a1d5a1c1a6eb2da3e6ef14b330b269e`, `0926f95f58828db98d3473d6d7bd44f0c30ff4f592a782cbdba7efdbfb66f8e4`다.

같은 `a1727ce9`, 부하 지문과 CPU 배치로 반복했다. 주문 3,600건을 최초 접수·확정했고 목적지 금액·영수증이 일치했다. 새 TCP 연결, 재제출, 상태 조회 실패는 0건이었고 기능 검사 18개가 통과했다. 최초 전송 9건이 기한을 넘겨 같은 실행의 서명은 `FAIL`, 실행 상태는 `incomplete`다. 가장 늦은 주문의 일지 기록 대기 시간은 134.306ms였고 일지 스레드 CPU 시간은 100.073ms였다. 발행기별 이벤트 루프의 실행 대기 누적은 8.1~21.0ms였다. 일지 대기 시간과 HTTP 호출 후 전송 시작까지의 지연이 모두 관측됐다. CPU 분리 조건은 두 번 중 한 번 기한을 충족해 선택 옵션으로 유지한다.

VM·디스크·DB를 모두 회수했다. 네 시험에서 새 과금 자원을 만들지 않았다. 반복 시험의 독립 검산, 조건 비교, 서명 영수증, 정리 보고서 SHA-256은 각각 `5eb74148a79be056e91e717087e896fa20cad9e2229ee6e56d4844578db993a5`, `12788fbee67d40d4a6b0f52ce98dbd0fb58a52177b5d39ec7e252cbe7ef75a08`, `4ba9ebe8b58c207d38d8d89bed755420659cdb5802e354fc20781ab4c0a725da`, `8d8cde8fdd17727d4b3b5c0c182326edb9507dca8b2d46c980c1f4cbaa0fbf23`이다.

### 12월 18일 · 전용 주문 WAL의 자동 체크포인트 비교

`4eab0853`의 `--defer-intake-wal-checkpoint`는 전용 저널의 자동 체크포인트 임계값을 WAL 약 128MiB에 해당하는 프레임 수로 높인다. 발행기는 기존대로 각 제출 전에 일지를 `synchronous=FULL`로 커밋한다. 검증기는 네 발행기의 실제 페이지 크기·임계값·동기화 설정·종료 직전 WAL 크기를 보고서에 보존하며, 큰 임계값을 등록한 시험에서 크기가 임계값에 도달하면 해당 설정의 인수를 거부한다. 원장을 닫아 독립 조회할 수 있는 파일로 정리한 뒤 같은 실행에 서명한다. 프로세스가 커밋 후 종료되는 시험에서 양쪽 설정의 자료를 복구했고, WAL이 열린 상태의 파일은 서명 입력으로 거부했다. [SQLite WAL의 커밋과 자동 체크포인트](https://www.sqlite.org/wal.html#automatic_checkpoint)

Mac의 SQLite에서 합성 주문 900건씩 세 쌍을 비교했다. 기본 임계값은 1,000페이지였으며, 4KiB 페이지에서 높은 임계값은 32,577페이지였다. 기본 WAL은 약 4.1MB, 높은 임계값은 약 69.7~70.7MB였다. 최초 일지 기록의 p95는 각각 0.214~0.328ms와 0.205~0.334ms였다. 가장 오래 걸린 기록은 세 쌍 중 두 쌍에서 짧아졌다. 두 설정에서 주문 의도·전송·응답의 독립 재조회에 성공했고 임시 파일을 회수했다. 이 비교는 로컬 일지 기록 구간을 측정했다. `sova-intake-wal-128m.17tKwH5X/summary.json`의 SHA-256은 `71747c3bb6aeb3acca78b781467b057b20358c8417f250989f5b387c240ec1ce`다.

별도 로컬 반복에서도 각 주문 원장을 닫기 직전 WAL 헤더의 체크포인트 순번을 읽었다. 세 쌍 모두 기본 임계값은 17, 높은 임계값은 0이었다. 이 순번은 로컬 일지 실험에서 직접 읽은 값이다. `sova-intake-wal-header.63twz9tm/summary.json`의 SHA-256은 `b3770a9e013578614820e5f3e639296a7b3377120132e3bb23e52100a6f6d2f6`다. [SQLite WAL 파일 형식](https://sqlite.org/fileformat2.html#wal_file_format)

같은 `4eab0853`, ARM64 Debian 8 vCPU, PostgreSQL 바이너리, 보안 패키지, 발행기별 TLS 연결 네 개 및 일지 스레드 CPU 분리에서 임계값만 바꿨다. 첫 상태 조회 추가 지연은 188ms였고 주문 간격과 최초 전송 기한은 62.5ms였다. 두 실행의 주문 3,600건은 모두 첫 시도에 접수·확정됐고 목적지의 금액·영수증이 일치했다. 발행기 네 개 모두 `synchronous=FULL`이었다.

| 자동 체크포인트 임계값 | 발행기당 종료 직전 WAL | 기한 초과 | 최장 최초 전송 | 일지 기록 p95 | 확정 시간 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1,000페이지 | 4.16~4.18MB | 47건 | 258.124ms | 5.87ms | 4,621.55ms | 5,259ms | `FAIL` |
| 32,577페이지 | 76.52~77.01MB | 31건 | 213.043ms | 4.58ms | 3,377.66ms | 1,130ms | `FAIL` |

높은 임계값에서도 최초 일지 기록 대기가 최대 177.02ms였다. 응답 헤더 대기 p95는 기본 임계값 48.80ms에서 높은 임계값 30.16ms로 낮았고 동시에 전체 요청의 상태 확인 수가 달랐다. 이 한 쌍에서 시간 차이의 원인은 확정할 수 없다. 높은 임계값은 전용 비교 옵션으로 유지한다. 두 실행의 DB·VM·디스크는 회수했다. 신규 클라우드 자원은 없었다. 기본과 높은 임계값의 독립 검산, 조건 비교 SHA-256은 각각 `e161798bec0b4f10530c0d7dc8bbe24d4c3780c103ccc5c467160d8aeae6d1de`, `5a63b0bb75b39faa2c556bb6aad5d270656f6a5a0ae41fd57a20e5d3d6674a68`, `9e04660c74c542986abd2a747f7c88400d091e758d2dc070e90592afa0d8eef0`이다.

### 12월 18일 · 새 주문의 첫 일지 기록 단축

`f997386d`는 새 주문을 기록할 때 요청 ID와 고객·멱등 키를 읽기 전에 SQLite 고유성 제약을 적용해 삽입을 시도한다. 이미 있는 요청이나 키와 충돌하면 원래 경로에서 요청 의도와 금액을 확인한다. 첫 주문에 대한 의도·예약 시각·제출 시도는 여전히 한 트랜잭션으로 커밋되고 그 뒤에 전송한다. 다른 의도·다른 금액·같은 키의 다른 요청은 거부되며 기존 기록이 보존되는지 회귀 시험에서 확인했다.

Mac에서 전체 동기화와 전용 WAL을 사용해 `4eab0853`과 `f997386d`로 새 주문 900건씩 세 쌍을 비교했다. 모든 쌍에서 SQLite 가상 명령의 중앙값은 171개에서 109개로 감소했다. 스레드 CPU 시간 중앙값은 세 쌍에서 줄었고 벽시계 p95는 두 쌍에서 줄었다. 양쪽 원장을 닫고 요청·예약 시각·제출 시도를 다시 읽은 뒤 파일을 회수했다. 로컬 원문 `sova-intake-offer-opcodes.5f8qkfc_/timings.jsonl`의 SHA-256은 `095dbcce0322cf493d8c0e2f6d2977f5fdcb19246d543061f7fb578c90e052e9`다.

이전 소스로 만든 DB를 수정본에서 열어 원래 기록과 일치함을 확인했다. 수정본에서 같은 멱등 키의 다른 요청을 거부하고 새 키로 주문을 추가했다. 파일을 닫은 뒤 독립 조회로 두 요청을 확인했다.

기본 WAL 임계값 1,000페이지와 같은 Debian VM·PostgreSQL 도구·보안 패키지·부하 지문을 대조했다. 두 소스에서 주문 3,600건을 첫 시도에 접수·확정했고 목적지 데이터가 일치했다. 기능 검사 18개를 각각 통과했다.

| 소스 | 최초 전송 기한 초과 | 최장 최초 전송 | 일지 기록 p95 | 확정 시간 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `4eab0853` · 기본 임계값 | 47건 | 258.124ms | 5.87ms | 4,621.55ms | 5,259ms | `FAIL` |
| `f997386d` · 첫 실행 | 4건 | 134.400ms | 0.99ms | 1,252.22ms | 1,170ms | `FAIL` |
| `f997386d` · 반복 실행 | 1건 | 76.599ms | 0.65ms | 1,247.03ms | 1,234ms | `FAIL` |

첫 기록 p95와 응답 헤더 대기 p95가 함께 낮아졌다. 가장 늦은 요청은 예약 콜백부터 작업 시작까지 40.666ms, 작업 시작부터 HTTP 호출까지 85.966ms를 사용했다. 후자의 일지 기록 대기는 5.428ms였고 다른 쓰기 호출과의 겹침은 0건이었다. `f997386d` 첫 실행의 독립 검산, 조건 비교, 서명 영수증, 정리 보고서 SHA-256은 각각 `b61c62fe82135cbbb0e8005aa949792ca7b820c7febfa79761c7cfac3eddd898`, `7b35a22cc030534e2ad05b95e52197a41e741e4fdfe7cd4cf6daff48bb37f26d`, `dcacbad684183fa98ecdcd07bb452e8f5e81469ce2f92795e5aac4727d074adc`, `53abeb36af54be103e407521e10deb8c41933b928b0afdaa7c0b8078f25b50fe`다.

반복 실행은 첫 실행과 코드와 부하 지문이 같았다. 새 TCP 연결·재제출·상태 조회 실패는 0건이었다. 3,600건을 최초 시도에 접수하고 목적지에서 모두 확정했으며 기능 검사 18개를 통과했다. 유일한 기한 초과의 예약 콜백은 50.614ms 늦었고 일지 기록 대기는 5.000ms였다. 같은 실행의 판정 `FAIL`과 상태 `incomplete`를 서명 원문에서 검산했다. 운영 인수의 62.5ms 기준은 미충족이다.

네 전용 VM·디스크·DB를 모두 회수했고 새 과금 자원을 만들지 않았다. 반복 실행의 독립 검산, 조건 비교, 서명 영수증, 회수 기록 SHA-256은 각각 `afe35e1c78cf2780fbc6830f290542e742184a7afee6a871455f5605d5e0bd99`, `fd70673e92c1bbe2324d1cfb315d2124f035740a499b2931a486b85d4dfa5cd7`, `13fe2de75900a189b8917163cfc0b2e25b35bba636c1228edfce7ca1b3ee9b25`, `16f01184d3e26ef952a809675290f358d307ca8de0919ad9371f431aa4a01fb1`이다.

### 12월 18일 · 상태 조회 묶음과 주문 확정 시간

`becae05b`에서 `--intake-status-batch-wait-ms`를 선택하면 대기열에서 첫 유효 조회를 꺼낸 뒤 지정된 시간 동안 다른 주문 ID를 모은다. 32개에 도달하면 즉시 전송하고 취소된 대기자는 제외한다. 기본 묶음 대기 상한은 25ms다. 검증기는 HTTP 요청 수, 요청에 포함된 ID 수, 두 개 이상을 보낸 요청 수의 일관성을 확인한다. 대기 상한 변경은 서명에 사용하는 부하 지문에 기록된다. 최초 제출 기한은 원장에 실제로 저장한 전송 시각으로 판정한다.

300ms 조건의 첫 실행에서는 발행기 네 개, 전용 VM, SQLite 전체 동기화, TLS 연결 네 개, 첫 상태 조회 추가 지연 188ms, 주문 간격과 최초 전송 기한 62.5ms를 유지했다. 주문 3,600건을 첫 시도에 접수해 모두 확정했고 목적지 금액·영수증이 일치했다. HTTP 조회 요청 1,820건에 주문 ID 3,674개를 보냈다. 그중 1,798건은 ID가 두 개 이상이었다. 최종 확정 시간 p95는 1,545.90ms, 쓰기 정지 상한은 1,796ms였다. 전송 기한 초과는 13건이었고 최장은 138.359ms였다. 기능 검사 18개가 통과했으며 같은 실행의 서명 판정은 `FAIL`이었다. 시험 DB·VM·디스크는 회수했다. 독립 검산, 서명 영수증, 회수 기록 SHA-256은 각각 `1969063803e19908e4474a347852c33da252201a9f672badfcbc39b8b8b191b9`, `e34bd023b0869d318e85dc2ebd64601a3e6ef70a6cd6c2bb5738c3ce02560e99`, `c08b2be80637174715b8392bdd532c856e2308ce9897d2b6b4cb81fcff8368d8`이다.

25ms 대조 실행은 같은 커밋, VM 템플릿, PostgreSQL 실행 파일, 보안 패키지, 발행기 설정을 사용했다. 서명 대상 부하 설정의 유일한 차이는 상태 조회 묶음 대기였다. 두 실행 모두 재제출과 상태 조회 실패가 0건이었다. 모든 주문이 완료 예산 15초를 지켰으며 쓰기 정지 상한은 두 실행 모두 예산 5초 안이었다.

| 묶음 대기 상한 | HTTP 조회 요청 | 조회에 포함된 주문 ID 합계 | ID 두 개 이상을 담은 요청 | 확정 시간 p95 | 최초 전송 기한 초과 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 25ms | 3,621건 | 3,622개 | 1건 | 1,247.94ms | 4건 | `FAIL` |
| 300ms · 첫 실행 | 1,820건 | 3,674개 | 1,798건 | 1,545.90ms | 13건 | `FAIL` |
| 300ms · 반복 실행 | 1,806건 | 3,611개 | 1,798건 | 1,516.47ms | 2건 | `FAIL` |

이 한 쌍에서 상태 조회 요청 수는 약 49.7% 줄고, 확정 시간 p95는 297.96ms 늘었다. 대조 실행의 독립 검산, 조건 비교, 서명 영수증, 회수 기록 SHA-256은 각각 `e90818eee58d39a76fab1ca273a38a5eae3f00ba91d670be5fdcecc3f550cc7a`, `2a3f7db88f3193024e5cfaa0479c49b67503456a1d4c24bb39d4cda8c5e2ea0c`, `5ea46bd1840ae7b434c8f71a504882c2917099d1f62c6350ff9997178a8fb0b3`, `e0467c1b3bc219b7b878331f8859e13dcca414479e7049bfdda526654f66fa5e`다.

300ms 반복 실행은 첫 실행과 코드·부하 지문이 일치했다. 기본 대조 대비 조회 요청 수가 50.1% 감소했고 완료 시간 p95는 268.53ms 늘었다. 주문 3,600건을 모두 최초 접수·확정했고 목적지 금액·영수증이 일치했다. 같은 실행의 쓰기 정지 상한은 1,293ms였다. 기한을 넘긴 두 건에서 예약 콜백이 각각 68.975ms와 7.313ms 늦었고, 일지 기록 대기는 각각 27.598ms와 68.843ms였다. 최장 최초 전송은 97.474ms로 서명 `FAIL`을 검산했다. 300ms 설정은 상태 조회 요청을 줄이는 선택 옵션으로 유지한다. 기본값은 25ms다.

세 시험의 전용 DB·VM·디스크를 모두 회수했다. 반복 시험의 독립 검산, 조건 비교, 서명 영수증, 회수 기록 SHA-256은 각각 `61a9338bc231ba8a908ff62bff6c20dc23be2dafbea36c8057593531fe1a28fc`, `c7eef5d11ceed6ce749e853dd631d4b1b9bc7f196202dcba05f26320c5ec79a3`, `2059ff97dacdb4c9a9dfdfd5977c10e65d6d3a979335aafa530a0ea9f065feb7`, `0569d823c45e63543605f62238d995d0acd97added34c9ca903d0800fc451462`다.

같은 `becae05b`의 AWS 출발·GCP 목적지 서명 시험 설정으로 개인 계정의 읽기 전용 사전 점검을 실행했다. 두 공급자의 등록 신원과 이미지 등 읽기 검사는 통과했다. GCP 준비 판정은 참이고 AWS는 EC2 Instance Connect에 필요한 기존 역할을 찾지 못해 준비 판정이 거짓이었다. 클라우드 자원과 역할은 생성하지 않았다. 교차 클라우드 실부하와 운영 자격은 미검증이다. 사전 점검 보고서 SHA-256은 `4984559792d451ffd304fc18850b869cee90e8a01ab10ab8cf8c431aac2932fd`다. [서명된 교차 클라우드 주문 시험의 사전 점검](aws-gcp-direct-qualification.md#awsgcp-db-페어의-서명된-주문-부하-검증)

### 12월 18일 · 재시도 대기열의 주문 조회 비용

`e35613c8`은 처리기가 다음 주문을 가져올 때 기존 인덱스에서 조회 시작 시점까지 준비된 주문만 읽는다. 잠긴 행은 건너뛰고 오래된 처리 권한으로 재제출하거나 결과를 확정하지 못하게 한다. 주문의 만료 시각은 처리 권한을 기록할 때 다시 확인한다. 스키마나 인덱스 추가 없이 적용할 수 있다. [PostgreSQL 함수의 변동성과 인덱스 조회](https://www.postgresql.org/docs/17/xfunc-volatility.html)

로컬 PostgreSQL 17.12의 전용 처리 계정으로 변경 전후를 교대로 각각 200회 실행했다. 합성 주문은 같은 실행의 4,096건이었다. SQL 응답을 받을 때까지 측정했고 각 반복의 처리는 롤백했다. 표의 제외 행은 `EXPLAIN (ANALYZE, BUFFERS)`에서 대기열 조회가 읽은 뒤 제외한 행이다.

| 시험 조건 | 제외 행 수 | 조회 중앙값 | 조회 p95 |
| --- | ---: | ---: | ---: |
| 4,096건 모두 재시도 대기 | 4,096 → 0 | 1.628 → 0.310ms | 2.585 → 0.595ms |
| 1건 처리 가능·4,095건 재시도 대기 | 4,095 → 0 | 2.994 → 1.995ms | 4.586 → 2.972ms |

별도 실제 TLS PostgreSQL에서 정확한 `e35613c8`의 통합 시험 14개와 단위 시험 2,782개가 통과했다. 통합 시험에서 처리기 두 개가 만료된 처리 권한을 다시 가져가려 할 때 하나만 성공했고, 이전 권한으로 제출하거나 확정할 수 없었다. 전용 PostgreSQL을 정리했다. 비교 원문과 TLS 시험 보고서 SHA-256은 각각 `4e11919875a5c067e441a031c7e8adcfe948812ae0fa875846add997f31cbb7e`, `b5d4533e8c600b1b7b4c10f6ed054727d2bde96cbcce5e8b62a1e9493b6e4751`이다.

ARM64 Debian VM에서 같은 25ms 조회 묶음, 발행기 네 개, SQLite 전체 동기화 조건으로 이전을 실행했다. 새 회귀를 포함한 기능 검사 19개가 통과했다. 최초 접수·최종 확정 3,600건의 목적지 금액과 영수증이 일치했고, 재제출·상태 조회 실패는 0건이었다. 쓰기 정지 상한은 2,152ms, 주문 확정 시간 p95는 1,291.43ms였다. 최초 제출 5건이 62.5ms를 초과해 서명 판정은 `FAIL`이었다. 그중 3건은 최초 요청의 일지 기록 대기가 63.07~87.05ms였고 나머지 2건은 예약 콜백이 53.63~56.07ms 늦었다. 시험 DB와 VM·디스크를 정리했다. 독립 검산, 서명 영수증, 회수 기록 SHA-256은 각각 `76575b829cd37cd5f322305a7aa457588d688ab8526b032b70b84939cc8fc992`, `a6bae11a67bb90b624d6bcbacd69dd2376f0d15e18c4b90aa39189590baa89e4`, `ec2ebfbb4c27ec573876c19533aac2596de0ecd9b4af897a3ba2823b3b68692d`다.

`41005b35`는 발행기가 일지 작업을 요청한 때부터 일지 작업자가 시작할 때까지, 원장 트랜잭션을 수행하는 동안, 트랜잭션이 끝난 뒤 발행기가 다시 동작할 때까지의 시간을 각각 기록한다. 세 구간을 한 단조 시계로 재고 합계가 전체 대기 시간과 맞는지 확인한다. 최초 전송의 기한과 서명 판정에는 원래 제출 시각을 사용한다.

이 버전으로 같은 VM 템플릿, PostgreSQL 실행 파일, 보안 소스와 등록 부하를 사용해 다시 시험했다. 기능 검사 19개가 통과했고 주문 3,600건의 접수·확정과 목적지 금액·영수증이 일치했다. 재제출·상태 조회 실패는 0건이었다. 쓰기 정지 상한은 1,221ms, 확정 시간 p95는 1,269.64ms였다. 최초 전송 12건이 기한을 넘겼고 최장 264.93ms여서 서명 `FAIL`을 검산했다. 늦은 12건 중 5건은 새 TCP 연결을 사용했다.

3,600건 전체에서 일지 요청 대기 p95는 0.62ms, 트랜잭션 실행 p95는 0.53ms, 완료 후 발행기가 다시 동작하기까지의 p95는 0.46ms였다. 가장 오래 대기한 두 주문은 일지 작업 시작까지 각각 160.39ms와 164.89ms를 썼고 트랜잭션은 각각 0.70ms와 0.13ms였다. 별도 초과 건에서는 트랜잭션 자체가 48.34ms 걸렸다. 이 결과만으로 대기 증가의 원인이나 인덱스 변경의 전체 지연 효과를 확정할 수 없다.

두 실행에서 로컬 DB·VM·디스크 회수를 확인했고 신규 클라우드 자원은 없었다. 진단 실행의 독립 검산, 세 실행의 부하 대조, 서명 영수증, 회수 기록 SHA-256은 각각 `0f037754e5decd5d7276a2c08807384e4e8bc1bd167c2055b0261d0fca048a73`, `ba74ff682d9b6547498179ea8406e37f7434bc8aecb07f0d9470a7d33c6b4485`, `5a7431b7e70300fb0fd1e2aff2f13f904869e654749bb31fcc6e55cc1df6806f`, `a01d5237b5ad312c8cc57281b82f0dd7782a0083b60775480e0f1f571d42688f`다.

### 12월 18일 · 일지 작업의 우선순위 대조

`8faeefb3`에서 동일 소스와 VM 템플릿, PostgreSQL 실행 파일, 보안 패키지와 부하로 일지 대기 순서만 비교했다. 첫 주문 기록을 우선하는 조건에서는 진행 중인 트랜잭션을 끝낸 뒤 다른 대기 작업을 연속 네 건까지만 앞지를 수 있었다. 두 실행 모두 62.5ms 최초 전송 기준과 SQLite 전체 동기화를 유지했다. 기능 검사 19개를 각각 통과했고, 두 실행 모두 주문 3,600건의 목적지 금액·영수증이 일치했다. 재제출·상태 조회 실패는 0건이었다.

| 일지 대기 순서 | 첫 기록이 앞선 횟수 | 일지 작업 대기 p95 | 최초 전송 기한 초과 | 최장 최초 전송 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 도착 순서 | 0건 | 0.15ms | 0건 | 59.496ms | 1,222ms | `PASS` |
| 첫 주문 우선 | 4건 | 1.33ms | 22건 | 520.144ms | 1,853ms | `FAIL` |

첫 주문 우선 조건에서 늦은 주문 중 6건은 새 TCP 연결을 사용했다. 가장 오래 지연된 주문의 TCP 연결 대기는 85.05ms였고, 별도 주문의 일지 작업 대기는 최대 266.02ms였다. 대조 실행과의 차이를 우선순위 하나의 효과로 볼 수 있을 만큼 반복하지 않았다. 관측한 이점이 없어서 `4f6b5acc`에서 실험 옵션을 제거했다.

두 VM·디스크와 시험 DB를 회수했다. 비교 보고서 SHA-256은 `dbf5ab83ebf5184e31453d9748de166ca606110160e83075b9742480a5dd95d6`이다. 도착 순서와 첫 주문 우선 실행의 서명 영수증은 각각 `438078c30b4470e25ff6a4fa31c4bd14752af4ceebb9c904b98288a3112a2aba`, `62cfd7ee2e33253a4ee599f87b4def0ae67c26a7859af0f580470d6d2580f646`이다.

실험 옵션을 제거한 `4f6b5acc`에서 대조군과 같은 환경·등록 부하로 반복했다. 기능 검사 19개가 통과했고 주문 3,600건 모두 최초 접수·최종 확정됐으며 목적지 금액과 영수증이 일치했다. 쓰기 정지 상한은 1,175ms, 주문 확정 시간 p95는 1,265.14ms였다. 최초 전송 한 건이 75.849ms를 기록해 서명은 `FAIL`이었다. 이 요청에는 새 TCP 연결이 없었다. 예약 콜백이 57.738ms 늦었고, 일지 기록에 1.615ms, 기록 완료에서 발행기 재개까지 12.938ms가 걸렸다. 반복 실행의 DB·VM·디스크를 회수했다. 세 실행에 신규 클라우드 자원은 없었다. 반복 실행의 비교 보고서, 서명 영수증, 회수 기록의 SHA-256은 각각 `377d2e76cbd582df4b7585ed3c3916f6bdc0f52db91ca17b6cc735673bde2223`, `f52ff0e8445d3d05f7617fb9a1275955336a3e2b039dcdb681d0dbfe8bf018f9`, `104dbc0331c5875669b6664f73c43d2cdd5d809f2f21aba9a63240fb207731d7`이다.

### 12월 18일 · Azure Blob 목록의 변경 검출

`0d2bdc79`는 등록한 Azure Blob 경로의 버전 목록을 같은 시간·권한 한도에서 두 번 읽는다. 두 조회에서 이름·버전·크기·ETag·현재 버전 표시가 모두 일치하면 인벤토리 파일을 발행한다. 페이지를 순회하는 사이 현재 버전이 교체되면 파일을 발행하지 않는다. 로컬 TLS의 Azure 응답 시험에서 여러 페이지에 걸친 동일 목록과 교체된 버전을 각각 확인했다. 실제 Azure 연결 및 고객 데이터는 아직 인수하지 않았다. `4f6b5acc`의 관련 검사 32개가 통과했고 시험 보고서 SHA-256은 `66975aedb4c3b629c4fd9dc9333c1ae048739d2202152b294fa0f7e5c1478981`이다. [목적지의 Azure Blob 검증](../design/destination-parity.md#azure-blob-경로의-버전-목록과-업무-파일-대조)

### 12월 18일 · 일지 작업에 전용 가상 CPU를 배정한 대조

`f4b229a5`는 Linux 부하 시험에서 일지 작업자에 발행기와 서비스가 사용하지 않는 가상 CPU 하나를 배정할 수 있게 한다. 발행기 네 개의 CPU, 일지 작업자 네 개의 CPU와 서비스 CPU를 등록한 부하 지문에 포함하고 실행 시 확인한 배치와 대조한다. 서비스를 실행할 CPU가 세 개보다 적으면 시작하지 않는다. 별도 배정을 선택하지 않으면 일지 작업자는 기존 서비스 CPU를 사용한다. 부하·일지 동기화·최초 전송 판정 기준 관련 단위 시험 93개가 통과했다.

ARM64 Debian VM 두 개를 순차 사용했다. 이미지·PostgreSQL 바이너리·보안 패키지·등록한 주문 일정은 같았다. 두 실행에서 Linux 시스템 서비스는 CPU 0~2를, 발행기 네 개는 CPU 4~7을 사용했다. 일지 분리 시험은 서비스 CPU 0~2와 일지 CPU 3을 사용했다. 대조군은 서비스와 일지 작업자가 CPU 0~3을 함께 사용했다.

| 가상 CPU 배치 | 일지 대기 p95 | 최초 전송 기한 초과 | 최장 최초 전송 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 서비스와 일지 공유 | 0.14ms | 3건 | 88.310ms | 1,188ms | `FAIL` |
| 일지 전용 CPU 하나 | 0.77ms | 13건 | 189.469ms | 2,308ms | `FAIL` |

두 실행에서 기능 검사 19개를 각각 통과했다. 주문 3,600건을 각각 최초 접수·확정했고 목적지 금액과 영수증이 일치했다. 재제출·상태 조회 실패는 0건이었고, 쓰기 정지 5초와 고객 완료 15초 기준은 모두 충족했다. 최초 전송 기한 62.5ms는 두 번 모두 미충족이다. 전용 CPU 시험에서는 예약 콜백이 최대 109.36ms, 일지 작업 시작이 최대 109.90ms 늦어졌다. 이 한 쌍으로 지연 원인을 단정할 수 없다. 전용 배정은 비교 옵션으로 유지하고 기본 배정으로 사용하지 않는다.

두 실행의 DB·VM·디스크를 모두 회수했고 신규 클라우드 자원은 없었다. CPU 배치·업무 영수증·서명 대조 보고서 SHA-256은 `f1f32b47d5db55ac19d193fea5c876617b20a63baea467bec0a64d6d1bf5c307`이다. 공유 조건과 전용 조건의 서명 영수증 SHA-256은 각각 `60abf2389edb5cb296efcb5920aad86ce8273a103e89bec0fbd4d8dc0fdb2f1a`, `27b80d407e73485d820a2930e5f379084926051757628173e432c1228e17deee`다.

### 12월 18일 · 주문 대기열 관측의 수집 종료 확인

`ceb0d6cb`의 주문 대기열 조회는 같은 Prometheus 대상과 수집 시각의 `up`과 `scrape_duration_seconds`를 건수 표본과 함께 확인한다. Prometheus는 수집 시작 시각을 기록하므로 DB 표본은 그 뒤에 만들어질 수 있다. DB 표본 시각이 수집 종료보다 1ms 넘게 뒤인 경우나 소요 시간 표본이 누락된 경우는 미확인으로 표시한다. 관련 관측 단위 시험 114개를 통과했다. [Prometheus 수집 지표](https://prometheus.io/docs/concepts/jobs_instances/)

정확한 `ceb0d6cb`의 실제 로컬 TLS PostgreSQL과 주·보조 Prometheus에서 API 조회와 권한 회수 뒤 이전 표본 숨김을 확인했다. 권한을 재등록한 뒤 조회가 복구됐고, 주 Prometheus 종료 뒤 등록된 보조 Prometheus에서 조회가 계속됐다. DB 관측 권한을 다시 회수하면 보조 경로도 미확인이 됐다. 통합 시험 14개를 통과했고 관측기·컨테이너·DB를 회수했다. 실행과 관측 근거의 SHA-256은 각각 `dcb883a8c26fcae70eda1a33df631929c27055b380142a8809796676989fe5bb`, `7e866b1f7fc4c7bf8c311ec1920549e6946975d76d3c6baff50a25fdc705d0e2`다.

### 12월 18일 · 상태 조회 기록과 일지 작업자 계측

`48b3fccf`의 상태 조회 일지는 요청의 시계·생성 시각과 기존 제출 유무를 SQLite 문장 하나로 읽는다. 기존 요청이나 제출 이력이 없으면 기록을 추가하지 않는다. 기존 제출이 있고 확인 단계로 이동하면, 조회 시도를 디스크에 커밋한 뒤 HTTP 요청을 보낸다. 기존 형식과 SQLite `synchronous=FULL`을 사용한다. 회귀에서는 기록이 없는 조회의 거부, 미확정 제출의 조회 복구, 재시작 뒤 다른 시계 구간의 처리 시간을 합산하지 않는 동작을 확인했다. 관련 단위 시험 93개를 통과했다.

Mac에서 이전 구현과 새 구현을 번갈아 합성 주문 600건씩 비교했다. 초기 제출은 매번 일지에 저장했고, 조회 시도 기록의 경과 시간만 측정했다. 같은 구성에서 명령을 합쳐 쓰는 후보는 SQLite 명령 중앙값이 77개에서 101개로 늘어 채택하지 않았다. 실제 반영본은 77개에서 75개로 줄었다. 조회 기록 p95는 세 쌍에서 각각 283.73→189.68µs, 158.78→122.03µs, 124.98→116.33µs였다. 각 파일을 닫은 뒤 새 코드에서 다시 읽어 주문마다 제출과 조회가 이어졌음을 확인했고 시험 파일을 회수했다. 명령을 합쳐 쓰는 후보와 반영본 비교 로그의 SHA-256은 각각 `1aeece63e62b70da18311df6db00d3c0a1589928ac583ea5a3ae0b70009db865`, `fbec823030a936aaa4c90d82ef7c607c1f04756a9b205e00deecbc1bd7b98f74`다.

`204ad0a2`는 Linux 시험의 발행기 이벤트 루프와 SQLite 작업자 각각에 대해 커널의 실행 시간과 실행 대기 시간을 읽는다. 수집은 부하 구간 전후에만 수행한다. 커널이 값을 주지 않거나 읽는 동안 카운터가 감소하면 수치에 포함하지 않는다. 각 주문의 최초 전송 판정은 여전히 영수증에 기록한 일정과 실제 전송 시각으로 계산한다.

`48b3fccf`를 서비스 CPU 공유 조건에서 3,600건의 승인된 부하로 시험했다. 주문 전부를 최초 접수·확정했고 목적지 금액과 영수증이 일치했다. 기능 검사 19개가 통과했고 쓰기 정지 상한은 1,700ms였다. 첫 전송 기한을 넘긴 23건 때문에 같은 실행의 서명은 `FAIL`이었다. 가장 늦은 첫 전송은 429.540ms였고, 이 주문에서 일지 대기는 1.684ms, 새 TLS 연결 협상 구간은 410.832ms였다. 별도 주문에서는 일지 트랜잭션 구간이 142.047ms였다. 시험 DB·VM·디스크를 회수했다. 독립 검산과 서명 영수증의 SHA-256은 각각 `13cf21fbd749869a49643b161d6c9a424b9cf280f5f124bf450c28d2dff59193`, `369afa027b9d7b1d593e08e7f6fef274472838f0e09e9eff33a5f903e536397e`다.

`204ad0a2`에서도 대조군 `f4b229a5`와 같은 VM 템플릿·CPU 배치·PostgreSQL 실행 파일·부하 지문을 사용했다. 신규 두 시험에서 각각 주문 3,600건을 최초 접수·확정했고 목적지 금액·영수증이 일치했다. 재제출과 상태 조회 실패는 0건이었다. 세 실행의 전체 지연 차이를 SQLite 조회 변경의 효과로 단정할 수 없다.

| 소스 | 최초 전송 기한 초과 | 최장 최초 전송 | 주문 확정 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `f4b229a5` · 기존 조회 | 3건 | 88.310ms | 1,247.30ms | 1,188ms | `FAIL` |
| `48b3fccf` · 통합 조회 | 23건 | 429.540ms | 1,409.31ms | 1,700ms | `FAIL` |
| `204ad0a2` · 작업자 계측 | 2건 | 106.248ms | 1,247.60ms | 1,446ms | `FAIL` |

작업자 계측 실행에서 네 SQLite 스레드의 누적 커널 실행 대기는 각각 28.40~76.41ms, 발행기 이벤트 루프는 각각 5.29~20.29ms였다. cgroup CPU 제한에 따른 대기는 0이었다. 이 값은 게스트에서 읽은 실행 가능 상태의 누적 대기다. 전송 기한을 넘긴 두 주문은 기존 TLS 연결을 썼다. 한 건은 예약 콜백이 45.617ms 늦었고, 다른 한 건은 SQLite 기록 구간이 56.397ms 걸렸다. 19개 기능 검사를 통과했고 시험 DB·VM·디스크를 회수했다. 세 실행의 부하 대조와 반복 실행의 독립 검산·서명 영수증 SHA-256은 각각 `dbddc3cd0619c506e63511c4c155f725f94a5a084127752f9c104b2cd09856bc`, `1a48a621d7a033b88380919f5d6e5071fbb6aaa0bfcda440524cd972fcea982e`, `eafd474c68c201213686ce731337878720007f86132466fa6c018223068a952f`다.

같은 `204ad0a2`에서 개인 AWS 출발지와 GCP 목적지를 읽기 전용으로 확인했다. GCP는 준비를 통과했으며 AWS 읽기 검사는 성공했지만 등록 경로에서 필요한 EC2 Instance Connect 역할이 없었다. 전체 준비 판정은 미충족이다. 신규 클라우드 자원은 만들지 않았다. 준비 검사 원문의 SHA-256은 `6229709e80fcf6168d7cf5275e282aa87c7370b89092d8ba27170bcbae08794a`다.

### 12월 18일 · 유휴 TLS 연결 재사용 대조

`23b35d28`은 로컬 이전 검증에서 발행기 HTTPS 연결의 유휴 유지 시간을 6~60초 범위로 선택하게 한다. 전체 연결 풀을 미리 연 독립 게이트웨이 시험에서만 설정하며 서버는 발행기보다 5초 더 길게 연결을 유지한다. 이번 대조에서는 발행기당 연결 네 개를 사용하고 요청의 전송 기한과 확인 조회 설정을 고정했다. 선택한 양쪽 유지 시간을 등록한 부하 지문에 기록한다. 기본은 발행기와 게이트웨이 모두 5초다. [HTTPX 연결 풀 설정](https://www.python-httpx.org/advanced/resource-limits/) · [Uvicorn 시간 제한](https://uvicorn.dev/settings/#timeouts)

실제 로컬 TLS로 게이트웨이 동작을 확인했다. 두 클라이언트의 유휴 만료를 60초로 고정하고 6.2초 뒤 다시 호출했다. 게이트웨이 5초 조건에서는 새 TCP 연결 한 개가 열렸고 65초 조건에서는 열린 연결을 재사용했다. 전용 프로세스와 인증서 파일을 회수했다. 결과 SHA-256은 `aed3f9986d278fa75ec7c6b615cd70c03ecc1e12cce51a34cf56636a00dacbe0`이다. 관련 단위 시험 93개를 통과했다.

`23b35d28`에서 같은 Debian ARM64 VM 템플릿, CPU 배치, PostgreSQL 실행 파일, 보안 패키지, 주문 주기를 사용했다. 두 VM 실행은 발행기·게이트웨이의 유휴 시간만 달랐다. SQLite 일지는 전체 동기화를 유지했다. 각 실행에서 기능 시험 19개가 통과했다. 주문 3,600건을 최초 제출에서 접수하고 확정했으며 목적지 DB의 금액과 영수증이 일치했다. 재제출과 상태 조회 실패는 0건이었다.

| 발행기 / 게이트웨이 유휴 시간 | 새 TCP 연결을 연 최초 전송 | 62.5ms 초과 | 최장 최초 전송 | 주문 확정 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 5초 / 5초 | 0건 | 10건 | 189.551ms | 1,308.42ms | 2,180ms | `FAIL` |
| 60초 / 65초 | 0건 | 6건 | 140.015ms | 1,283.08ms | 1,820ms | `FAIL` |

기한을 넘긴 주문에서도 최초 전송 중 새 TCP 연결이 관측되지 않았다. 가장 늦은 주문의 SQLite 트랜잭션은 기본 조건에서 147.659ms, 연장 조건에서 97.554ms였다. 별도 주문의 예약 콜백 지연은 각각 89.052ms, 90.344ms였다. 이 부하에서 유휴 시간을 늘려 연결을 더 많이 재사용했다는 근거는 없으므로 5초 기본값을 유지한다.

두 실행에서 전용 DB·VM·디스크를 회수했고 클라우드 자원을 만들지 않았다. 독립 대조 보고서 SHA-256은 `20dae7d066de5f26c5d371816c6d55b3e103e784c9e230853f91175d209acc99`이다. 기본 조건과 연장 조건의 서명 영수증 SHA-256은 각각 `9c07f39085287d3615f81218ca38a947590ae31e6da57055b7a3e717c38194b9`, `d70eb6683d900a2585b69b7c718cff15b321acaf25de932fbab06fa8ee3e788b`다.

### 12월 18일 · 같은 소스의 이전 프로그램 재검증

`23b35d28`을 로컬 HTTPS와 실제 출발지·목적지·제어 TLS PostgreSQL에 연결해 14개 시험이 모두 통과했다. 등록된 계획의 주문 접수·확정과 DB 대조를 각 2건, 이전 전·후의 지연 기준을 각 10건 확인했다. 다른 DB·일지·쓰기 권한의 증거를 거부했고, 최근 증거와 보안 보류의 상태가 실행 단계에 반영됨을 확인했다.

Azure Blob 객체 및 Key Vault 버전은 통제된 공급자 관측을 사용했다. 비용은 합성 견적을 실제 HTTPS로 제출했다. 모델 품질은 승인된 호출 영수증을 대조하는 합성 입력으로 정상 결과, 오답, 지연 초과를 구분했다. 각 공급자에서의 실제 실행은 이 시험의 범위 밖이다. 전용 DB 세 개를 회수했고 고정 소스 차이는 발견되지 않았다. `program` 실행 보고서 SHA-256은 `8276eb23a8587771059b8e5221104759b7e089211d7c4549a6a76e487783f697`다.

### 12월 18일 · 주문 일지의 커밋 경과 시간 분리

`d8bd984a`는 첫 주문의 의도·도착 시각·첫 전송 시도를 같은 트랜잭션에 기록한 직후 시간을 읽는다. 이 경계까지의 처리 시간, 이후 커밋 반환까지의 경과 시간과 작업자 CPU 시간을 구분한다. SQLite 전체 동기화와 커밋 완료 후 HTTP 전송 순서를 유지하고 서명 판정에는 기존 실제 전송 시각을 그대로 사용한다. 별도 DB 연결에서 커밋 전에는 기록이 보이지 않고 최초 HTTP 전송 시점에는 보이는 것을 포함해 관련 단위 시험 119개를 통과했다.

기본 TLS 설정과 같은 ARM64 Debian VM 템플릿, CPU 배치, 데이터베이스 실행 파일, 부하 지문과 SQLite 설정으로 반복했다. 3,600건이 최초 제출에서 접수·확정됐고 목적지 금액과 영수증이 일치했다. 재제출과 상태 조회 실패는 0건이었다. 기능 시험 19개가 통과했다. 첫 전송 1건이 62.5ms 기한을 넘겨 전체 서명은 `FAIL`이었다. 쓰기 정지 상한은 1,304ms였다.

| 첫 주문 일지 구간 | p95 | 최장 |
| --- | ---: | ---: |
| 트랜잭션 시작부터 커밋 직전 | 0.20ms | 9.54ms |
| 커밋 직전부터 반환 | 0.19ms | 28.48ms |
| 커밋 구간의 작업자 CPU 시간 | 0.18ms | 13.35ms |
| 작업자 대기 | 0.24ms | 23.88ms |
| 주문 예정 시각부터 예약 콜백 | 7.43ms | 89.23ms |

기한을 넘긴 전송은 115.985ms였다. 예약 콜백 지연은 89.234ms, 일지 작업자 대기는 23.878ms, SQLite 트랜잭션 전체는 0.339ms였으며 이 중 커밋 반환까지는 0.077ms였다. 작업 시작 이후 Python 가비지 컬렉션과 21.721ms가 겹쳤다. 겹치는 시간은 별도로 합산할 수 없다. 이 실행의 지연은 주로 예약 콜백과 작업자 대기에서 관측됐다. 과거 실행의 147ms 트랜잭션 지연은 이번에 재현되지 않았다.

시험 DB·VM·디스크를 회수했고 새 클라우드 자원을 만들지 않았다. 독립 대조 보고서와 서명 영수증의 SHA-256은 각각 `625433087e42e1a47cffef6382f6604058d0130e60095166ac1fcb186ae1148c`, `37600f774f52c6d5beb94410e6f9c9d4a6f1d766661d80a4ab520c50150dc320`이다.

### 12월 18일 · 목적지 주문 불일치의 실패 서명과 게시

`129351e0`에서 실제 출발지·목적지·제어 TLS PostgreSQL을 사용했다. 원본 쓰기 정지 중 접수한 시험 주문의 목적지 금액을 변경하자 등록된 읽기 전용 CLI의 서명이 `FAIL`을 반환했다. API는 해당 서명을 `201`로 받았고 같은 이전 계획의 조회 결과에서 실패를 확인했다. 공개 관측에는 대조 보고서의 지문만 포함됐고 실행 권한이 발급되지 않았다. 시험 금액을 복원한 뒤 검증기가 주문 2건의 영수증을 다시 대조했다.

완료한 DB 조회에서 접수한 주문이 누락되면 `FAIL`, 같은 누락을 발견했어도 조회가 불완전하면 `UNKNOWN`임을 별도로 확인했다. 단위 시험 89개와 이전 프로그램 통합 시험 14개가 통과했다. 시험 DB 세 개를 회수했고 신규 클라우드 자원은 없었다. 실행 보고서와 불일치 검증 요약 SHA-256은 각각 `9e168d339efdf1f8f9d0b99746676b693d8e3e9140868c34f2d2b20c70f5010e`, `88b4e5fc23003e0ecad15f6434e797b02457503836ff5f89c97a17e58044172b`다.

### 12월 18일 · HTTP 실패와 수집 중단을 구분한 전환 관측

`9208f4c9`에서 실제 로컬 mTLS Prometheus와 TLS PostgreSQL을 사용했다. 양쪽 관측을 모두 확보한 구간에서 목적지 HTTP 401을 수집했다. 같은 등록 API에 `FAIL`이 게시됐고, 앞선 `PASS`가 만료되기 전에 이전 계획 조회가 실패로 바뀌었다. 공개 응답에는 이전 정상 관측의 요약이 표시되지 않았다.

별도 실행에서 목적지의 표본 수집을 멈추자 서명 `UNKNOWN`이 게시됐다. 앞선 `PASS`가 아직 유효한 동안에도 전환 실행기가 목적지를 활성화하지 않았다. 출발지 경로를 유지하고 양쪽 쓰기를 막았다. 실제 Prometheus에서 수집 복구를 확인하고 새 `PASS`를 게시한 뒤에 목적지 활성화·경로 전환과 게이트 영수증 저장을 확인했다.

단위 시험 150개와 통합 시험 2개를 통과했다. 전용 Prometheus 컨테이너와 PostgreSQL을 회수했고 신규 클라우드 자원은 없었다. 실행 보고서와 통합 결과 XML의 SHA-256은 각각 `8de5fa714117bb0c4f6380af296ac13c72e01b544e31c14cfa6635e742edd9e2`, `f45c117709a75e615298109ee5c734ae2d47edc260b69926d9c02eb29066efa8`다.

### 12월 18일 · 이전 시험과 청구 기간의 대조

`cb46c70c`는 앱·테넌트·실행 ID와 청구 파일 SHA-256을 대조한 뒤, 청구 기간이 이전 시험 전체를 포함하는지 확인한다. UTC 자정을 넘긴 시험에서 한쪽 날짜만 있는 자료, 시험 종료 전에 수집한 자료, 고정 지문이 없는 시험 청구 자료는 금액을 숨긴다. 요청한 기간의 앞뒤 여유는 허용하되 해당 금액은 공급자의 기간별 보고·잠정 귀속으로 표시한다.

로컬 Chromium·Keycloak PKCE·TLS PostgreSQL에서 합성 청구액을 조회했다. 청구 파일을 바꾸거나 같은 실행의 관측 파일을 교체한 뒤 새로고침하자 귀속 금액이 사라졌다. 관측을 교체한 경우에는 현재 HTTP 지표가 계속 표시됐다. 별도로 이전 732초 AWS·GCP 실측의 보관 자료를 다시 읽었다. 시험 기간 일치는 확인했고 두 공급자의 실제 청구액은 미확인으로 유지했다. 공급자 API를 새로 호출하지 않았다.

서버 단위 시험 134개, 콘솔 시험 184개, 실제 브라우저 통합 시험 2개가 통과했다. 전용 DB와 브라우저 인증 컨테이너·네트워크를 정리했다. 브라우저 실행 보고서와 보관 자료 재확인 SHA-256은 각각 `adf728800971c2714c8096ae75b07ed416c7629dbf9ce606d16bccf258884028`, `ffe72abbf717e6d89208688ac772b7e902482d884578e28468455102771bf18a`다.

### 12월 18일 · 원본 접근 차단 상태의 목적지 재기동

`82c2c386`은 로컬 첨부 저장 경로의 쓰기 실패를 `503`으로 반환한다. 저장 경로를 끊었을 때 업로드가 완료 처리되지 않았다. 경로 복원 뒤 같은 첨부 ID로 두 번 재시도해 하나의 완료 행과 감사 이벤트 하나만 남긴 것을 확인했다.

독립 TLS PostgreSQL 두 곳, 전용 Versity와 OpenBao에서 출발지 앱 DB 로그인을 막고 원본 파일 경로를 닫았다. 목적지 구성 파일로 새 앱 인스턴스와 세션을 만들었다. 이전된 메시지와 첨부 두 개를 읽었고 같은 상태에서 새 첨부를 생성했다. 저장소에서 암호문을 확인했고 복귀한 출발지에서 첨부 세 개와 등록 테이블 일곱 개를 대조했다. 시험 제어기가 관리하는 DB 복귀 연결은 보존했다.

별도 Chromium·HAProxy 시험에서 실제 HTTPS/WebSocket으로 출발지→목적지→출발지 재접속과 메시지 네 건의 중복 없는 표시를 확인했다. 사용 권한을 회수하자 이후 첨부 다운로드는 거부됐다. 단위 시험 60개, 상담 앱 25개, TLS 전환 3개, 브라우저 1개가 통과했다. 전용 PostgreSQL·S3 컨테이너·볼륨을 회수했고 신규 클라우드 자원은 없었다. 상담 앱·TLS 전환·브라우저 실행 보고서의 SHA-256은 순서대로 `a5c7c723c7f515238c17996d9075cf3f8bd075035b0c84a15a21dd7c40046820`, `1cf5cd882d2134cbb8535c5a507c4ec4f489eed37e845898a75e9c830a9ddde9`, `1b9d54289ba0bcbcdfc32928df558d85c38382cbf55743a3ee63bf32235bd786`이다.

### 12월 18일 · 신규 주문 접수의 DB 왕복 감소

`eed824ff`의 주문 접수는 실행 잠금 획득 뒤 기존 주문 조회와 신규 삽입을 한 SQL 문으로 처리한다. 새 스냅샷과 동기 커밋을 유지한다. 동시 제출은 같은 영수증을 받았고, 용량 한도에서 기존 주문 재접수는 같은 영수증을 반환했다. 읽기 전용 검증 계정은 기존 접수 상태만 조회할 수 있다.

같은 전용 TLS PostgreSQL에서 수정 전·후·후·전 순서로 각 150건의 신규 접수와 150건의 동일 키 재접수를 시험했다. 신규 접수의 SQL 실행 호출은 건당 4회에서 3회로 줄었다. 두 버전에서 재접수는 3회였다. 트랜잭션 시작과 커밋은 이 횟수와 별도로 유지했다. 신규 접수 p95는 이전 3.34~3.49ms, 변경 뒤 3.06~3.21ms였다. 동일 키 재접수 p95는 이전 1.27~1.99ms, 변경 뒤 2.11~3.85ms였다. 이 수치는 한 호스트의 순차 측정 범위다.

별도 Apple Silicon 로컬 시험은 독립 TLS PostgreSQL 세 대와 HTTPS, 네 발행기에서 62.5ms 간격으로 실행했다. 시험 19개를 통과했고 3,600건이 최초 접수·확정됐다. 목적지의 금액과 영수증이 모두 일치했다. 재제출과 상태 조회 실패는 0건, 쓰기 정지 상한은 1,269ms, 고객 확정 p95는 1,244.76ms였다. 최초 전송 기한을 넘긴 주문은 4건이며 최장은 140.046ms였다. 그 주문은 예약 콜백이 89.432ms 늦었다. 등록된 같은 실행의 서명을 독립 검산했고 `FAIL`과 `incomplete`를 확인했다.

전용 DB·게이트웨이·집행 프로세스를 회수했다. 새 클라우드 자원은 없다. 로컬 전후 대조, 부하 독립 검산, 서명 영수증의 SHA-256은 각각 `6dc991c7807bb1d13edda58a72032faeb10a4e150ba1d87663d43a2c6ad6f006`, `8a53430219d86a267c1a5740107572e5390af804b005aa1a65339083f1cdf5aa`, `8a55ee3a56ab302d4d4291381f91d0fc784eaf31ddc563a3968d2fa94dc8d105`다.

### 12월 18일 · 예약 콜백과 첫 주문 일지 작업의 시간 분리

`9ab3b87c`는 발행기 타이머가 실행된 즉시 첫 주문 일지 기록을 작업자에게 넘기는 방식이다. 시험 설정의 예약 시각과 전송 기한을 유지했고, 발행기는 같은 주문 기록의 전체 동기화가 끝난 뒤 HTTPS 본문을 전송했다. 단계 측정과 동기화 회귀를 포함한 단위 시험 116개가 통과했다.

앞선 `eed824ff`와 같은 Apple Silicon 호스트에서 실행마다 TLS PostgreSQL 세 대, HTTPS와 네 발행기를 사용했다. 독립 검산에서 이전 시험과 62.5ms 간격 및 지연 한도, 부하 지문이 일치했다. 두 반복 실행에서 각각 기능 시험 19개가 통과했고 3,600건을 최초 접수·확정했다. 목적지의 금액과 영수증이 모두 일치했고 재제출이나 상태 조회 실패는 없었다.

| 실행 | 기한 초과 | 최장 최초 전송 | 고객 확정 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 기존 순서 | 4건 | 140.046ms | 1,244.76ms | 1,269ms | `FAIL` |
| 콜백에서 일지 등록 A | 6건 | 166.102ms | 1,231.24ms | 1,610ms | `FAIL` |
| 콜백에서 일지 등록 B | 2건 | 77.740ms | 1,225.69ms | 1,551ms | `FAIL` |
| 기존 순서와 새 계측 | 1건 | 64.609ms | 1,211.00ms | 1,471ms | `FAIL` |

변경 조건에서 예약 콜백이 실행된 뒤 SQLite 작업 등록까지의 p95는 0.08ms와 0.11ms였다. A의 가장 늦은 요청에서는 콜백 자체가 97.075ms 늦었고 작업자가 다시 40.369ms 대기했다. 다른 요청은 일지 트랜잭션에서 102.603ms를 썼다. 기한 초과가 6건과 2건으로 달라 동일 호스트의 두 반복에서 일관된 개선을 확인하지 못했다. `cc6a7a77`에서 기존 발행 순서를 복원하고 `271d07f8`에서 시간 계측만 유지했다.

두 실행의 전용 DB, HTTPS 게이트웨이와 집행 프로세스를 회수했다. 신규 클라우드 자원은 없다. A·B 비교 보고서 SHA-256은 `279c18446983d7ebcc133bc933ba19d406a84e32173dcb6dc194868535b055a9`, `4cf28f02a1021282761433cb78fd9d9bd56a375de40bfeef190bba13b50a3e0b`다. 서명 영수증 SHA-256은 `86ac4171463828453d830b787ea2461387a0c3fcbc417ffaeb1bd58e3eb6ab66`, `7edf0247f3e6fc034ba0bd3e084e41adb78afb4e56fd26681e66cd69ec8c0d64`다.

`271d07f8`에서도 같은 부하 지문, 3,600건의 금액·영수증 일치, 재제출과 조회 실패 0건을 확인했다. 예약 콜백에서 일지 작업 등록까지 p95는 0.22ms였다. 기한을 넘긴 주문은 콜백이 55.674ms 늦었고 등록은 0.133ms, 작업 시작 대기는 2.861ms, 트랜잭션은 3.651ms였다. 단위 시험 115개와 실제 TLS 통합 시험 19개가 통과했다. 전용 DB와 시험 프로세스를 회수했다. 대조 보고서와 같은 실행의 서명 영수증 SHA-256은 `cecce396c966e38c548d8eea74f5c61c5b85294fd2f73ed163f5b5e4026e8752`, `55c9aa5a1b769bab7022773969508628a52bdec9ce49aa18cb7cffa25715db6a`다.

### 12월 18일 · 경보와 함께 관측한 HTTP 실패의 전환 차단

기존 검증기는 HTTP 실패를 대조하기 전에 활성 경보가 있는 구간을 거부하므로, HTTP 실패와 경보가 함께 있으면 `UNKNOWN`을 발행했다. `f7e35276`은 등록한 두 환경의 카운터·경보 표본과 시간 한도가 유효하면 HTTP 실패를 `FAIL`로 서명한다. 경보만 감지했거나 등록한 표본이 부족하면 `UNKNOWN`을 유지한다. 실패가 단독으로 전환을 허용하는 권한은 없다.

실제 로컬 mTLS Prometheus로 상태 확인 요청의 HTTP 401과 같은 구간의 경보를 수집했다. HTTPS 제출 API가 그 기록을 받았고 최신 판정이 `FAIL`인 동안 이전 정상 요약은 표시되지 않았다. 실제 TLS PostgreSQL을 사용하는 이전 실행기는 앞선 `PASS`의 유효 시간 안에 해당 `FAIL`을 선택했다. 원본 트래픽 경로는 유지하고 양쪽 앱 쓰기 권한은 닫은 상태를 검증했다. 복구 뒤 새 `PASS`가 게시되자 원본 쓰기는 닫은 채 목적지 쓰기와 경로를 활성화했다.

Chromium과 Keycloak PKCE로 같은 계획의 전환 전 게이트 영수증을 조회했다. 현재 지표가 만료된 뒤에도 당시 게이트 영수증을 열 수 있음을 확인했다. 단위 시험 54개와 로컬 통합 시험 2개가 통과했다. 전용 DB·Prometheus·인증 컨테이너와 시험 네트워크를 회수했다. 신규 클라우드 자원은 없다. 실행 보고서, 전환 상태 대조, 브라우저 결과의 SHA-256은 각각 `80aa73a13b448eb78448eff7b9852b90fe01b9c2f97651f8b7a52307bc5e4892`, `1a44e7913c69ec7451ad43ee4bdb1424a01249856bcc4a2a3964e632aab74811`, `0488eef3e69a1572edbb7a55afcda505f608dc8c4a51769c7d40c67351860cc2`다.

### 12월 18일 · 복구 작업 중 응답이 유실된 뒤 같은 명령 확인

실제 로컬 TLS PostgreSQL에서 주문 50건을 복사한 직후 작업자 프로세스를 종료했다. 첫 복구 작업자에는 상태 조회 응답 유실을 주입했다. 기존 구현은 다음 복구 작업자에게 첫 복구 임대 번호로 명령을 다시 만들게 해 원장의 원래 명령과 지문이 달랐다. `5b319dea`는 복구 증명에 결속된 미결 효과에서 최초 명령과 실행 임대 번호를 읽고, 현재 승인 계획의 같은 단계와 대조한다.

같은 명령을 두 번 읽었고 복사 작업 실행은 한 번이었다. 원본 쓰기 권한은 닫힌 채 목적지 쓰기와 트래픽 경로가 활성화됐으며 주문 50건이 보존됐다. 복구 증명 발급에는 전용 시험 관측기를 사용했다. 운영에서 원격 요청이 종결됐는지 판단하는 경로는 고객 환경에서 검증해야 한다. 단위 시험 82개와 TLS 통합 시험 8개가 통과했고 전용 DB를 회수했다. 신규 클라우드 자원은 없다. 변경 전 재현, 변경 뒤 실행, 읽기 결과의 SHA-256은 각각 `044a868e646ba87556d42b6a5eb1c301ee7f43218416e935e5b20ea52c6c636a`, `604bff08b8bb2fa7d2f34fa51035846de5067f3fb8099597350b7a411d282405`, `ec5e0ed778c058ecf5c17f41cb2c603314000f0383f0f34095ab5609019cbdb2`다.

### 12월 18일 · 물리 복구 관측자의 후속 서명과 조회 작업자 교체

물리 복구 관측기는 기존에 만료된 변경 임대에서만 독립 증거를 발행했다. 조회 전용 작업자도 중단된 경우에는 같은 미확정 승격·경로 변경을 다시 확인할 증거가 나오지 않았다. `7c1229c0`은 만료된 조회 임대가 해당 효과의 지문을 보유한 경우 새 종료 증거와 두 PostgreSQL 잠금을 확인해 서명한다. 기존 서명은 소유자가 바뀐 뒤 사용할 수 없고, 새 서명도 원래 변경 명령만 읽도록 범위를 제한한다.

`a191ed7d`는 보호 모드의 조회 결과가 미확정이면 해당 임대만 만료시키고 큐 메시지의 완료 처리를 보류한다. 시험에서는 교체된 작업자의 종료 근거를 받은 뒤 같은 승격을 읽어 확인했다. 승격 실행은 한 번이며, 경로 전환과 두 효과의 영수증이 저장된 뒤에 큐 완료 응답이 생성됐다. 실제 로컬 TLS PostgreSQL에서 두 잠금, 변경 권한 없는 서명자, 동일한 미확정 명령, 만료 임대, 기존 서명 재사용 거부를 확인했다. Pod 종료와 대기 서버 상태에는 전용 시험 입력을 사용했다. 이 변경 범위는 등록된 물리 복구 Job이다.

`065ed59e`는 컨테이너 검증 보고서에 SQL 링크의 지문을 함께 저장한다. 처음에는 기능 시험 120개가 모두 통과했으나 검증기가 링크 두 개를 실행 중 변경으로 판단했다. 수정 뒤 같은 이미지의 시험 120개와 소스·시계·정리 검사를 통과했고, 별도 네이티브 TLS 시험 16개 및 집중 단위 시험 33개가 통과했다. 전용 DB·컨테이너·네트워크를 회수했고 신규 클라우드 자원은 없다. 전체 실행과 네이티브 실행의 SHA-256은 `a2eba859a74701c249352fa6f0a55dcc804a07dfbee3ce7746e33e524d67fe74`, `67a213de1643629ef8428ccb7024ccb0f155994f65f0ab662f16171975b13dcb`다. 승격·경로 재대조 보고서 SHA-256은 각각 `b786286a9d4cc1b337481894dc79047cf3670ee1c93e0ac364ae69644307f555`, `b544f292458035d6ad150edcb4658bfc1f4c9fd9731bae9a14062d552deb8285`다.

### 12월 18일 · 실제 Kubernetes Job의 작업자 두 차례 교체

Sova `64423d206e8fa324ab7ae987f8a3f3196d2b185c`와 Security `27e6e85514a7cbb3e43d216464b72d9bd78f3fcf`를 ARM64 kind에서 실행했다. 실제 TLS PostgreSQL에서 복제된 대기 서버를 준비하고, 출발 서버를 중지한 뒤 연결이 차단됐음을 확인했다. 시험은 최초 승격의 성공 응답과 첫 복구 작업자가 실제로 읽은 승격 결과만 유실시켰다. 임대 시계는 조작하지 않았다.

| 검증 경계 | 실행 결과 |
| --- | --- |
| 작업자 교체 | 한 Job UID에 연결된 서로 다른 Pod 세 개에서 종료 코드 `75 → 75 → 0`을 확인했다. |
| 독립 증거 | 별도 관측자가 실제 Kubernetes 종료 상태와 PostgreSQL 잠금을 확인했다. 두 Ed25519 서명을 검증했고, 원장에서 각 서명이 직전 임대 만료 뒤 새 임대 획득 전에 기록됐음을 대조했다. 복구 임대는 세대 `2`, `3`에서 같은 미확정 승격의 지문을 사용했다. |
| 승격 및 경로 | 승격 요청 1회, PostgreSQL 타임라인 `1 → 2`, 경로 전환 요청 1회와 경로 버전 `1 → 2`를 확인했다. 두 실행 영수증이 저장됐다. WAL 근거를 준비하기 시작한 뒤 큐 완료와 경로 전환을 확인하기까지 58.03초가 걸렸다. |
| 사용자 요청 및 재전달 | HTTPS 경로에서 기존 주문을 읽고 새 주문을 제출했다. 중복 제출과 같은 큐 이벤트의 재전달 이후에도 목적지 DB에는 주문 두 건만 있었고 추가 승격이나 경로 변경은 발생하지 않았다. |

큐는 로컬 Moto HTTP 에뮬레이터를 사용했다. EC2 종료 응답은 시험용이며, 실제 출발 PostgreSQL이 연결을 거부한 뒤에만 종료됨으로 응답했다. 출발지 중지 후 승격 전 HTTPS `503`을 관측했다. 이 실행으로 고객 AWS 권한, 실제 SQS 재전달 또는 서비스 무중단은 확인하지 않았다. 전용 네임스페이스, kind 노드와 시험 이미지 태그를 회수했다. 신규 클라우드 자원은 없다.

시험 이미지 digest는 `sha256:ec17b1715b5cc97185ec8e23141be07b036b62770d1927a141b3299cf6fd8384`다. 실행 결과와 정리 확인의 SHA-256은 각각 `d6d14718f9cc105807f7182357b8b65b657f9daba54140779797b98865a180ce`, `9b085c730978d148ca741ab2bb221df499cbb510be98b553d34889bbce9a9c75`다. 실행 스크립트와 응답 유실 시험 코드의 SHA-256은 각각 `6ab870fc20a3725be8c281253f606e108d17f2b66aaf6b95fc8e0e4140590717`, `e812c30a379b0a9d2002dae0005404b76724d3532eaa7c659828035b1e06e3e6`다. 원본은 로컬 `local-dev-records/`에 보존했다.

### 12월 18일 · 상태 조회 요청 단위의 일지 커밋

`2deb2de5`는 부하 검증 클라이언트에서 한 HTTP 요청으로 묶은 상태 조회의 시작과 결과를 각각 한 트랜잭션에 저장한다. 전체 동기화를 유지한다. 시작 커밋 뒤에 전송하고, 각 응답을 주문·접수 ID와 대조한 뒤 결과를 함께 커밋한다. 전송 후 대기자 한 명이 취소돼도 요청이 끝나면 그 조회의 수신 결과 또는 통신 오류를 함께 저장한다. 입력 오류가 있으면 조회 일지 트랜잭션 전체를 취소한다. 주문 제출의 기록·전송 순서와 개별 상태 조회 경로는 유지한다.

실제 SQLite를 사용한 회귀에서 주문 두 건을 조회할 때 HTTP 처리기에서 시작 기록 두 건을 읽었고, 수신 이후 독립 DB 연결에서 결과 두 건을 읽었다. SQLite가 실행한 커밋은 요청 전·후 합계 두 번이었다. 일부 항목이 유효하지 않은 묶음의 시작·결과가 부분 커밋되지 않는 경우를 포함해 관련 단위 시험 140개가 통과했다.

같은 ARM64 로컬 호스트에서 TLS PostgreSQL 세 인스턴스, HTTPS 발행기 네 개, 상태 조회 묶음 대기 300ms를 고정했다. `2deb2de5`를 먼저 실행하고 `c2653a94`를 같은 부하 지문으로 이어서 실행했다. 기능 시험은 각각 19개가 통과했고, 양쪽 실행에서 주문 3,600건을 모두 최초 접수·확정했다. 목적지의 금액과 영수증이 일치했고, 재제출이나 상태 조회 실패는 0건이었다.

| 지표 | 변경 전 | 묶음 커밋 |
| --- | ---: | ---: |
| 상태 조회 일지 행 / HTTP 요청 | 3,618 / 1,803 | 3,643 / 1,807 |
| 실행 기록과 앞선 회귀의 커밋 경계로 계산한 조회 커밋 | 7,236회 | 3,614회 |
| 주문 확정 p95 | 1,515.12ms | 1,526.06ms |
| 최초 전송 62.5ms 초과 / 최장 전송 | 12건 / 343.783ms | 13건 / 197.898ms |
| 쓰기 정지 상한 | 1,140ms | 2,155ms |
| 같은 실행의 서명 판정 | `FAIL` | `FAIL` |

조회 커밋 계산치는 약 50% 줄었다. 변경 조건에서 가장 늦은 요청의 예약 콜백은 119.204ms 늦었고, 별도 지연 요청에서는 기존 TLS 연결의 헤더·본문 전송 구간이 173.675ms였다. 이 두 순차 실행에서 최초 전송 기한은 충족하지 못했다. 쓰기 정지와 최장 지연의 차이를 일지 변경의 효과로 확정할 수 없다.

두 실행의 전용 PostgreSQL·게이트웨이·집행 프로세스를 회수했다. 신규 클라우드 자원은 없다. 독립 비교 보고서 SHA-256은 `b690cbad3fccb9c3779f0398f16d0c53b9c1207cb059165d7a835cf742763343`이고, 변경 전·후 서명 영수증 SHA-256은 각각 `6b4a5363601146a168e49a0f2166a5dbc7871c64d3a3a1692be81a6a0ec2e6b0`, `df6369de2aabde9920222e1c42d1c5a6fa000aad7c5ff23928a68c55bf6c7186`다.

### 12월 18일 · 등록한 발행 일정과 서명 판정

`73d5d031`은 부하 계약의 `offer_schedule`에 발행 간격과 발행기 수를 등록한다. 고정 간격 주문 클라이언트가 같은 시작점에서 정수 나노초로 예약 시각을 기록한다. 조회 전용 검증기는 주문 번호 전체가 중복 없이 존재하는지, 등록 간격과 공통 시작점이 일치하는지, 각 발행기의 원장에 배정된 슬롯이 들어 있는지 검사한다. 일정이 맞으면 전송 판정에 검증한 슬롯 수를 포함한다. 요약 검증기는 일정이 등록된 계약에서 같은 슬롯 수를 요구한다. 슬롯별 시각은 비공개 보고서에 보존한다.

같은 개인 Mac에서 독립 TLS PostgreSQL 세 곳, HTTPS와 발행기 네 개를 사용했다. 62.5ms 간격으로 예약 슬롯 3,600개를 확인했고 각 발행기에 900개가 배정됐다. 동일 이전에서 주문 3,600건을 최초 접수·확정했다. 목적지 금액·영수증이 일치했고 재제출과 상태 조회 실패는 0건이었다. 쓰기 정지 관측 상한은 1,178ms였다.

동일한 실제 대상 DB를 읽는 별도 판정에서 원장의 예약 시각 한 건을 변경하자 `UNKNOWN`을 반환했다. 같은 계획의 슬롯 확인 수가 빠진 서명 요약은 HTTPS 제출 API가 `422`로 거부했다. 원본에서는 첫 전송 기한을 넘긴 주문이 4건이고 최장은 130.849ms였다. 이 결과는 서명 `FAIL`과 `incomplete`로 게시됐다. 이 시험의 발행기는 한 호스트의 시계를 사용했다. 서로 다른 호스트의 시계나 고객 진입점에는 별도 인수가 필요하다.

관련 단위 시험 167개, 실제 TLS 통합 시험 19개와 Ruff가 통과했다. 전용 PostgreSQL·게이트웨이·집행 프로세스를 회수했고 신규 클라우드 자원은 없다. 독립 검산, 실행 보고서와 서명 영수증의 SHA-256은 각각 `4a16c6574c8aa369dafa0ef03d4ae18ca168d3272d158a42d9d87715fd8c225c`, `e259bf0176a72be0e674d41056fbb6f40c24ab342cdefd45ede6da943c7360f3`, `29f31b873cc127052960e438fe01eb429096f75a29d1274c54903f864a282ec5`다.

### 12월 18일 · 물리 복구 중 주문 접수와 목적지 확정

Sova `b730f374f7a4680de1190ceb1904e165d5398076`와 Security `27e6e85514a7cbb3e43d216464b72d9bd78f3fcf`를 사용했다. 전용 ARM64 kind에서 실제 TLS PostgreSQL 원본·대기 서버, 별도 접수 DB, HTTPS 주문 접수기와 집행기를 한 복구 실행에 연결했다. 원본과 대기 서버는 한 시험 Pod의 서로 다른 PostgreSQL 프로세스였다. 접수·집행·검증에 별도 DB 계정을 사용했다. 검증 계정에는 삽입·갱신 권한이 없고, 접수 API는 업무 앱의 자격으로 보낸 요청을 `401`로 거부했다.

| 실행 구간 | 확인 결과 |
| --- | --- |
| 출발지 DB 종료 뒤 | 직접 주문 요청은 `503`이었다. 접수 API는 주문 두 건을 `202`로 받았다. 같은 주문의 재제출에는 같은 접수증이 돌아왔고 같은 키의 다른 금액은 `409`였다. 두 주문의 집행이 연기됐고 대기 DB에는 기존 주문 한 건만 있었다. |
| 목적지 승격 뒤 경로 전환 전 | 경로가 출발지를 가리키는 동안 주문 한 건을 추가로 `202` 접수했다. 신규 주문 세 건의 최대 접수 응답은 81.175ms였다. |
| 목적지 전환 뒤 | HTTPS에서 접수한 세 건이 모두 목적지의 확정 영수증으로 바뀌었다. 새 접수기 Pod에서도 동일 키로 같은 영수증을 읽었다. 목적지 DB에는 기존 주문, 정상 전환 후 신규 주문, 대기 주문 세 건이 각각 하나씩 있었다. 주문·작업·영수증 표의 행 수는 각각 다섯 건이었다. |
| 복구 작업자와 큐 | 기존 승격 응답과 첫 조회 결과 유실을 주입했다. 작업자가 두 차례 교체됐고 별도 관측자의 서명 두 건을 대조했다. 승격과 경로 변경은 각각 한 번이었다. 같은 큐 이벤트 재전달은 추가 변경 없이 처리됐다. |

WAL 근거 준비부터 큐 완료와 목적지 경로 확인까지 57.425초가 걸렸다. 큐는 Moto HTTP 에뮬레이터를 사용했다. EC2 종료 응답은 실제 출발지 PostgreSQL을 중지하고 연결 거부를 확인한 뒤 제공한 시험 응답이다. 이 시험은 별도 접수 DB가 살아 있는 동안의 주문 접수를 확인했다. 고객 환경의 직접 요청 연속성, 클라우드 큐, 복구 시간 기준은 별도로 인수해야 한다.

재실행을 끝내고 두 시험의 전용 네임스페이스·노드·이미지 태그를 회수했다. 새 클라우드 자원은 없다. 시험 이미지 digest는 `sha256:3c41c78f34625118767569109dacef0c586aabaecc9f56869d641d67fb28d74d`다. 실행 요약과 정리 확인의 SHA-256은 각각 `8487dcfc0d4a21e324ac9296a9cc5b5a0a2ad72e7a5ace1ff53648bceea61145`, `9b085c730978d148ca741ab2bb221df499cbb510be98b553d34889bbce9a9c75`다. 원본 스크립트·출력은 로컬 `local-dev-records/`에 보존했다. [실행 결과 JSON](../evidence/physical-recovery-durable-intake-20261218.json)

### 12월 18일 · 목적지 주문 커밋 뒤 집행기 종료와 영수증 복구

Sova `dbadf95a6ce704d34d9c3221fa0474784f066893`와 Security `27e6e85514a7cbb3e43d216464b72d9bd78f3fcf`를 전용 ARM64 kind에서 실행했다. 출발지 중단과 목적지 승격 사이에 두 건, 승격 뒤 경로가 출발지를 가리키는 동안 한 건을 별도 TLS 접수 DB에 받았다. 경로가 목적지로 바뀐 다음, 시험 전달층이 지정한 주문의 실제 성공 응답을 집행기에 돌려주기 직전에 버리고 집행기 프로세스를 종료했다.

| 검증 경계 | 관측 결과 |
| --- | --- |
| 종료 직후 | 목적지 TLS PostgreSQL에 지정한 주문·작업·영수증이 각각 한 건 있었다. 접수 DB에는 확정 영수증 없이 이전 집행기의 임대가 남아 있었다. |
| 작업자 교체 | Kubernetes가 같은 Job에서 다른 UID의 집행기 Pod를 띄웠다. DB 시계를 바꾸지 않았고 새 집행기는 임대 만료 뒤 한 번 더 작업을 획득했다. |
| 영수증 복구 | 새 집행기가 목적지에서 읽은 기존 주문 ID와 금액으로 확정했다. 업무 앱에서 지정 주문의 `POST`는 한 번이었다. 복구 구간에 받은 세 건이 모두 확정됐고, 새 접수기에 같은 키를 제출해 같은 영수증을 받았다. |
| 물리 복구 | 물리 복구 작업자는 별도로 두 차례 교체됐다. 서명 두 건과 실제 승격 한 건을 대조했고 큐 이벤트 재전달에 추가 승격이나 경로 변경이 없었다. |

큐에는 로컬 Moto HTTP 에뮬레이터를 사용했다. EC2 상태는 실제 출발지 PostgreSQL의 종료와 연결 거부에 결속한 시험 응답이었다. 고객 환경의 외부 접수기 장애나 실제 AWS 큐·권한은 별도 인수가 필요하다. 전용 네임스페이스·노드·이미지 태그를 회수했고 새 클라우드 자원은 없다.

시험 이미지 digest는 `sha256:76271be27129660cd72e4cfeb9622253d172f8182ddc9b17e4e1e62b49964685`다. 실행 요약과 정리 확인의 SHA-256은 각각 `d1bb8b42d12651103a62c9ceb3aa2683400e0bfdc7fc11965381382015f0c5b2`, `9b085c730978d148ca741ab2bb221df499cbb510be98b553d34889bbce9a9c75`다. 원본 스크립트·출력은 로컬 `local-dev-records/`에 보존했다. [실행 결과 JSON](../evidence/physical-recovery-dispatcher-loss-20261218.json)

### 12월 18일 · Kubernetes 접수기와 집행기 배포

`5d78189f`는 접수 전용 HTTPS 리스너와 집행 역할의 읽기 전용 준비 검사를 추가했다. `a1d5acce`는 별도 Deployment·Secret·ClusterIP·기본 차단 NetworkPolicy를 묶었고, `76b1e5f4`는 초기 컨테이너가 한 Secret 세대에서 비밀 파일을 복사하도록 했다. 업무 API 토큰은 집행기에만 둔다. 접수기는 고객 토큰과 등록한 고객 ID로 주문·접수증 API를 연다. [배포 입력과 연결 범위](../../deploy/kubernetes/order-intake/README.md)

| 검증 경계 | 실제 로컬 실행 |
| --- | --- |
| 서비스와 준비 확인 | ARM64 kind에 패키지를 적용했다. ClusterIP의 전체 DNS 이름으로 인증서를 검증하고 HTTPS 준비 응답을 확인했다. 접수 역할·집행 역할·읽기 전용 역할을 실제 TLS PostgreSQL에서 확인했고, 각 준비 검사는 지정한 역할에서만 성공했다. |
| 자격과 연결 | 두 컨테이너가 각자 필요한 파일만 UID `10001`의 `0600` 사본으로 읽었다. Kubernetes 서비스 계정 토큰은 마운트되지 않았다. 접수기에 직접 주문 쓰기를 요청하자 `404`였다. 시험 정책에서 접수기의 업무 앱 TCP 연결은 실패했고 집행기의 업무 호출은 성공했다. |
| 원본 종료와 목적지 복구 | 직접 업무 경로가 `503`인 동안 두 건, 목적지 승격 뒤 경로 전환 전에 한 건을 접수했다. 세 건을 목적지에서 확정했고, 접수기 Deployment를 롤아웃한 뒤 같은 접수증과 영수증을 읽었다. 목적지의 주문·작업·영수증 행에 중복이 없었다. |

이 실행은 로컬 kind·PostgreSQL과 Moto 큐를 사용했다. EC2 상태는 실제 출발지 DB 종료에 결속한 시험 응답이다. 고객 네임스페이스의 인증서, 방화벽·CNI, 접수 DB의 가용성은 현장에서 검증해야 한다. 관련 단위 시험 62개와 Ruff를 통과했고, 전용 네임스페이스·kind 노드·이미지 태그는 모두 회수했다. 신규 클라우드 자원은 없다.

Sova `a1d5accec85dbbbb78079ec7efd4f9777b67d402`에서 만든 시험 이미지 digest는 `sha256:5aba6e0704a842d291d55d08412f921dd4120685b31e32d518dc24d8f94449c6`다. 적용한 매니페스트의 SHA-256 `0ce17e4abc95471e758eca28add8db2636beb4dc5fcbf8774302d22f2fa4b5f8`을 `76b1e5f49d96f6f50addbfc8d496b00c4fcbe5ca`에서 다시 렌더링해 일치함을 확인했다. 실행 결과의 SHA-256은 `7388390039ef55d7fb715d8f78d402dd10ea38ba698d888250f0e2214922956b`다. [실행 결과 JSON](../evidence/kubernetes-durable-intake-deployment-20261218.json)

### 12월 18일 · 접수 DB의 역할 변경 방지

`2d9b261c06b9f0633834380c8a53b901cc05c3aa`에서 접수·집행·관측을 등록 시 확정한다. 같은 로그인과 계획의 재등록은 용도가 일치할 때만 허용한다. PostgreSQL의 행 수준 보안에서도 접수 용도와 현재 로그인 결속을 검사한다. [스키마 갱신과 기존 계정 처리](../design/durable-order-intake.md#배포-경계)

전용 TLS PostgreSQL 17.12에서 두 실행을 완료했다. 새 스키마에서는 접수·집행·관측 로그인의 용도 변경을 거부했고, 관측 로그인에 접수용 삽입 권한이 추가돼도 기존 주문 조회만 가능했다. 스키마 갱신 실행에서는 기존 주문·계정·연결을 유지하고, 관측 로그인은 조회를 계속했으며 집행 로그인은 기존 주문의 임대를 얻었다. 두 시험 모두 컨테이너와 네트워크를 회수했다.

역할 고정과 스키마 갱신의 `run.json` SHA-256은 각각 `4882e40a3177e108a9b7518f9794000ad93a5fc8b37ee9320134275fc4e4f850`, `3f48c2c440ed9b84dbf1750880b93903e38d27ff80ee421ad083dd53ecfa8438`다. 원문은 로컬 `local-dev-records/`에 보존했다.

`1e8148ff`부터 네이티브 인수에도 역할 고정 시험과 스키마 지문을 포함한다. 네이티브 TLS PostgreSQL 상태 조회·역할 회귀 15개가 통과했다. 시험 DB를 정리했고 새 클라우드 자원은 없다. `run.json` SHA-256은 `719fdb323d136e91e1629f634c1229e6c8a68256e625db61229c524777155e8b`다.

`2d9b261c`의 ARM64 이미지 `sha256:dccb31f6c271f31695b78d8b6c6d396fadb97343b95456c374980cf41e9fadab`를 별도 kind에 띄웠다. `76b1e5f4`의 배포 구성과 인증서가 적용됐고 실제 PostgreSQL의 출발지 종료, 승격 한 번, 목적지 경로 전환을 확인했다. 복구 중 받은 주문 세 건이 목적지에서 중복 없이 확정됐다. 접수기 교체 뒤 같은 영수증을 조회했고 동일 큐 이벤트의 재전달로 추가 승격이나 경로 변경이 생기지 않았다. WAL 관측부터 큐 완료·경로 확인까지 58.685초였다. 큐에는 Moto를 사용했고 EC2 상태 응답은 실제 DB 중지에 결속한 시험 응답이다. 전용 네임스페이스·노드·이미지 태그를 회수했다. 실행 결과와 정리 확인의 SHA-256은 `f6f501cea1bb01c9a32b821e165cd584ec40f19680012dc3d36f7aae4c5e7e35`, `9b085c730978d148ca741ab2bb221df499cbb510be98b553d34889bbce9a9c75`다. [실행 결과 JSON](../evidence/kubernetes-durable-intake-role-binding-20261218.json)

### 12월 18일 · 접수 역할 고정 후 동일 지속 부하 재검증

`fbb4c69d85b56323feb386bb12e4e98611f49152`에서 네이티브 TLS PostgreSQL 세 곳과 HTTPS 발행기 네 개로 이전과 동일한 62.5ms 발행 간격을 사용했다. 실제 TLS 통합 시험 20개가 통과했고 3,600건을 첫 시도에 접수해 모두 확정했다. 목적지 금액과 영수증이 일치했고 주문 재제출과 상태 조회 일시 실패는 0건이었다. 쓰기 정지 관측 상한은 1,374ms였다.

별도 검산에서 같은 실행의 예약 슬롯 3,600개와 증거 서명을 확인했다. 최초 전송 기한을 7건이 넘겼고 최장은 147.176ms였다. 가장 늦은 요청은 예약 콜백 지연 3.300ms, 첫 일지 기록 70.962ms, HTTP 호출부터 전송 계층에 도달하기까지 65.318ms를 기록했다. 일곱 요청 모두 새 TCP 연결을 시작하지 않았다. 관측된 시간 구간만으로 원인을 단정할 수 없다. 등록된 기준대로 서명 `FAIL`과 실행 상태 `incomplete`가 게시됐고, 부하 인수 자격은 발급되지 않았다.

제어·출발지·목적지 DB를 중지하고 시험 파일을 제거했다. 새 클라우드 자원은 없다. 독립 검산 SHA-256은 `74402788dd03a19668b8bd0320c8e4651a701a70d2417c3034564294956fff07`다. [서명 검산 결과](../evidence/durable-intake-signed-load-20261218.json)

### 12월 18일 · 전용 Debian VM의 지속 부하 비교

동일 실행 코드를 담은 `4c077d11c8fe38daad6e54e27bfbdbaa9f9db151`에서 Debian ARM64 VM 8 vCPU를 사용했다. TLS PostgreSQL 세 곳과 발행기 네 개에서 앞선 Mac 시험과 같은 62.5ms 간격, 주문 3,600건, 상태 조회 묶음 대기 300ms를 사용했다. VM 쪽의 발행 및 시스템 프로세스 CPU 배치가 달라 등록 프로필 지문은 별개다. 실제 TLS 시험 20개가 통과했고 주문 3,600건을 첫 시도에 접수·확정했다. 목적지 금액과 영수증이 일치했고 주문 재제출과 상태 조회 실패는 없었다. 쓰기 정지 관측 상한은 1,843ms였다.

최초 전송 기한을 초과한 요청은 Mac 7건, VM 25건이었다. VM의 최장은 339.308ms였다. 해당 요청에서 일지 처리 스레드 대기는 82.643ms였고, 일지 기록이 끝난 뒤 요청 코루틴이 다시 실행되기까지 98.063ms가 걸렸다. SQLite 커밋은 0.493ms였고, HTTP 호출에서 전송 계층 시작까지 152.048ms였다. 기한을 넘긴 요청은 모두 기존 TCP 연결을 사용했다. 이 결과만으로 VM 또는 특정 CPU 설정이 차이를 만들었다고 판단할 수 없다.

등록 계획의 서명 판정은 `FAIL`, 실행 상태는 `incomplete`였다. 독립 검산에서 전체 예약 슬롯과 서명 본문을 확인했다. 전용 DB·VM·디스크를 회수했고 새 클라우드 자원은 없다. 독립 검산과 VM 정리 기록의 SHA-256은 각각 `0dd64ff6f95682794a3adff324a9a1e383474d2f9ce3862975d682e306007123`, `b496b5badb8657623f693b6f95ef965e54a670690e53ca272338cc6bea88564b`다. [VM 서명 검산 결과](../evidence/durable-intake-signed-load-debian-20261218.json)

### 12월 18일 · Kubernetes 복구 중 주문 지표 수집

`f6b78c0880d5e6128dadcdfc852bef34175ad23a`를 ARM64 kind에 배포했다. 선택 배포에 접수기·집행기와 함께 읽기 전용 관측 서비스가 기동했다. 허용된 수집 네트워크에서 등록한 클라이언트 인증서로만 `/metrics`를 읽을 수 있었다. 인증서가 없거나 다른 CA에서 발급한 인증서를 제시하면 연결이 거부됐다. 관측 로그인과 접수·집행 로그인은 서로 다른 등록 용도를 쓴다. 접수·집행 로그인에 쓰기 권한을 회수해도 관측 역할을 사용할 수 없는지 확인했다. [배포와 수집 설정](../../deploy/kubernetes/order-intake/README.md#주문-대기-지표-추가)

| 같은 복구 실행의 구간 | 실제 Prometheus 조회 |
| --- | --- |
| 출발지 종료 뒤 | 대기 2건, 확정 0건 |
| 목적지가 쓰기를 받은 뒤 | 대기 0건, 확정 3건 |
| 관측 DB 로그인 등록 회수 | `up=0`, 확정 건수 시계열은 즉시 조회에서 제외 |
| 같은 관측 로그인 재등록 | `up=1`, 확정 3건 |

PostgreSQL의 실제 승격은 한 번이었고 세 주문은 목적지에서 중복 없이 확정됐다. 큐는 Moto를 사용했고 EC2 상태는 실제 출발지 DB 종료에 결속한 시험 응답이었다. 이번 검증은 실행 경로와 Prometheus 조회를 포함한다. 고객 수집기와 콘솔에서의 운영 인수는 별도로 확인해야 한다. 전용 네임스페이스·노드·이미지와 수집기 태그를 회수했다. 네이티브 TLS PostgreSQL 역할·상태 조회 시험 15개도 통과했고 시험 DB를 정리했다. 새 클라우드 자원은 없다.

관측을 포함한 시험 런타임 이미지는 `sha256:a0548dfa7317dd399d4b06a2380fe124ad209e83c8e2003e7908cd453baa2db5`, Prometheus 이미지는 `sha256:c523006440e714e0e53405b77e9f6ee668871d9855fc1c853fd43f5b990c34d2`다. 실행, 자원 회수, 네이티브 회귀 보고서 SHA-256은 각각 `c42c7c504f933b58d1709968d9aebd6d92688a334a662392235aec0d2e2b96e8`, `e5369e5fbec3b82dff99f8bd70164f638bd7bd9e9b3a9799260936a0c34997e0`, `e8abbf036786e366bec25ae17d84f304e3ed09eff30591f5af9f0014170af8a7`다. [같은 실행의 관측 결과](../evidence/kubernetes-durable-intake-observation-20261218.json)

### 12월 18일 · 복구 실행의 주문 상태를 감사 API로 조회

`dfecd8d1aa97a94fc9627f9dd465ee633fd48dfe`를 전용 ARM64 kind에 실행하고 실제 TLS PostgreSQL 복구, 관측 Pod, Prometheus와 HTTPS 감사 API를 연결했다. Prometheus의 조회 포트는 조회 전용 mTLS 자격을 받았다. 인증서 없는 요청과 스크레이프용 자격의 조회는 차단했다. 감사 API 인증에는 시험용 OIDC 발급자가 서명한 토큰을 사용했다. 미인증 `401`, 등록자·다른 테넌트 감사자 `403`, 미등록 앱 `404`를 확인했다.

| 같은 복구 실행의 구간 | 등록된 앱에 대한 감사 API |
| --- | --- |
| 출발지 종료 뒤 | 대기 2건, 확정 0건 |
| 목적지 활성화 뒤 | 대기 0건, 확정 3건 |
| 관측 로그인 회수 | `unavailable`로 응답하고 주문 수치를 숨김 |
| 같은 관측 로그인 재등록 | 대기 0건, 확정 3건 |

모든 응답은 실행 승인 권한을 부여하지 않았다. PostgreSQL의 실제 승격은 한 번이었고 복구 중 접수한 세 주문은 목적지에서 확정됐다. 모의 큐인 Moto와 실제 출발지 DB 중지에 결속한 EC2 상태 응답을 사용했다. 첫 실행은 Prometheus가 초기 집계를 수집하고 API가 범위 밖 요청을 거부하는 단계까지 확인했지만, 초기 감사 조회를 제한 시간 안에 확인하지 못했다. 같은 소스 재실행에서 전체 흐름을 확인했으며 첫 실패의 원인은 미확정이다. 두 실행의 전용 네임스페이스·노드·이미지 태그를 회수했다.

같은 Prometheus 이미지와 네이티브 TLS PostgreSQL의 기존 감사 조회 시험 15개가 통과했다. 콘솔의 `c7a52599`는 관측이 미확인이면 수치를 감추고 5초 뒤 다시 조회한다. 콘솔 단위 시험 184개와 빌드가 통과했다. Kubernetes 복구 시험은 감사 API까지 검증했으며 같은 복구 실행의 브라우저 확인은 남아 있다. 시험용 DB와 수집기를 회수했고 새 클라우드 자원은 없다.

성공·첫 실패·성공 실행의 자원 회수·네이티브 시험 원문의 SHA-256은 각각 `139850c091ae6a9cf97bfdc3ec58e7e82876c5188a4fd6a00ac1a59526435e95`, `d84eb565ba15668bcb0a19ec35dc6dcfccf763335e0c4110aec3610a8cf40e0d`, `e5369e5fbec3b82dff99f8bd70164f638bd7bd9e9b3a9799260936a0c34997e0`, `1b5e84a378c548c0aaaa3454df396b95af352ac2c2e52e83894d9243e5c99b6a`다. [복구 실행의 감사 API 결과](../evidence/kubernetes-durable-intake-audit-api-20261218.json) · [첫 실행 결과](../evidence/kubernetes-durable-intake-audit-api-initial-20261218.json)

### 12월 18일 · 주문 관측 계정의 열 수준 권한 제한

`d35a5d62`에서 새 관측 계정에는 집계에 필요한 범위·상태·시간·임대 열만 읽도록 부여한다. 관측기에 전용 계정 요구를 설정하면 주문 조회용 로그인으로 기동한 관측기는 지표를 발행할 수 없다. 등록된 관측 계정에 금액 열을 추가로 허용하자 지표 발행이 거부됐고, 그 권한을 회수하자 집계가 돌아왔다. 실제 TLS PostgreSQL과 mTLS Prometheus에서 역할·전환·상태 조회 통합 시험 16개를 통과했다. 단위 시험 2,799개도 통과했다. [관측 계정과 설정](../../deploy/kubernetes/order-intake/README.md#주문-대기-지표-추가)

`2b3142e1`의 별도 TLS PostgreSQL 시험은 다른 테넌트와 다른 실행에 각각 주문을 생성한 뒤 같은 관측 계정으로 직접 허용 열을 조회했다. 등록한 실행의 행만 반환됐다. 고객·금액·영수증·두 종류의 주문 식별자 조회는 거부됐다. 두 시험의 DB와 수집기를 회수했고 클라우드 자원은 생성하지 않았다.

네이티브 통합, Prometheus 수집과 범위 회귀 보고서 SHA-256은 각각 `d86c5a3180e25c173d4bc3d208941a855ada5f32047082dfd81f3af6d1f7d439`, `6d85fdf50e0c4d80778faf08c5165d17b564ec80732181d4610f652dac95a21b`, `00bc8820062bee508e738f62b185144947eed45264f9628158c8c4b3ed0b5c98`다.

### 12월 18일 · PostgreSQL 복구 중 Chromium 콘솔 확인

Sova `d35a5d62fd372588bc8d6514756c21549b367102`와 Security `27e6e85514a7cbb3e43d216464b72d9bd78f3fcf`로 전용 ARM64 kind를 실행했다. 같은 실행에서 실제 출발지 PostgreSQL을 중지하고 목적지를 한 번 승격했다. 관측 서비스는 집계용 열만 가진 새 DB 로그인을 사용했다. mTLS Prometheus와 감사 API의 결과를 Keycloak 26.8.2에 로그인한 실제 Chromium 콘솔에서 확인했다. 브라우저는 PKCE S256으로 로그인했고, 관측 중 제품 API에 쓰기 요청을 보내거나 브라우저 저장소에 베어러 토큰을 남기지 않았다.

| 구간 | 콘솔에서 확인한 결과 |
| --- | --- |
| 복구 전 | 대기 0건, 확정 0건 |
| 출발지 DB 중지 뒤 | 대기 2건, 확정 0건 |
| 목적지 활성화 뒤 | 대기 0건, 확정 3건 |
| 관측 로그인 등록 회수 | 주문 지표가 미확인으로 바뀌고 수치 표가 사라짐 |
| 관측 로그인 재등록 | 화면을 다시 열지 않아도 대기 0건, 확정 3건을 표시 |

세 주문은 목적지에서 중복 없이 확정됐다. 첫 브라우저 시험은 브라우저 응답을 읽는 시험 도구의 Python 이름 충돌로 중단됐다. 그 충돌을 고친 재실행에서 위 흐름을 끝까지 확인했다. 브라우저·IdP는 테스트용 루프백 경로를 사용했고, 큐에는 Moto를 사용했다. 고객 IdP와 실제 클라우드 큐는 별도로 인수해야 한다. 두 실행에서 전용 네임스페이스·노드·이미지 태그와 Keycloak 컨테이너·네트워크·부트스트랩 파일을 회수했다. 새 클라우드 자원은 없다.

성공 실행의 보고서, 자원 회수, 첫 실행 보고서, 실제 콘솔 진입 파일의 SHA-256은 각각 `28205938fb3646c767268d24ca015383e3c36f0478ff888b2caefee8f3a7a878`, `e5369e5fbec3b82dff99f8bd70164f638bd7bd9e9b3a9799260936a0c34997e0`, `e6970e80005286bef0ee2969a32cbe6b9595abfb7bd31583add7cc8e880eebe0`, `d2c4671d8b6ffd87a853a3a6f40912d5133a6c70d3dda22ce97170c73e2cdc13`다. [브라우저와 복구 검증 결과](../evidence/kubernetes-durable-intake-browser-20261218.json)

### 12월 18일 · 발행기별 주문 일지 CPU 배치 비교

`7786926c`의 ARM64 Debian VM 두 대를 순서대로 시험했다. 소스와 보안 패키지, VM 템플릿, PostgreSQL 실행 파일이 일치했다. 부하마다 주문 3,600건을 62.5ms 간격으로 예약했다. 발행기는 CPU 4–7, 서비스는 CPU 0–3을 사용했다. 일지 작업자가 서비스 CPU를 함께 사용하는 기존 배치와 각 발행기의 CPU에서 실행되는 배치를 비교했다. 등록한 부하 지문에는 두 배치를 각각 기록했다. 두 실행 모두 SQLite 전체 동기화와 동일한 전송 기한을 유지했다.

| 일지 작업자 배치 | 기능 시험 | 확정 주문 | 일지 대기 p95 | 첫 전송 기한 초과 | 가장 늦은 첫 전송 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 서비스 CPU 사용 | 21개 통과 | 3,600건 | 1.55ms | 26건 | 227.844ms | 2,768ms | `FAIL` |
| 대응하는 발행기 CPU 사용 | 21개 통과 | 3,600건 | 0.51ms | 38건 | 929.313ms | 1,281ms | `FAIL` |

두 실행에서 목적지 금액·영수증이 일치했고 재제출과 상태 조회 실패는 0건이었다. 발행기 CPU를 사용한 실행에서 가장 늦은 주문의 일지 대기는 0.270ms였다. 같은 발행기의 다른 HTTP 호출 두 건이 진행 중이었고, 기존 TLS 연결에서 HTTP 호출부터 전송 계층 시작까지 920.686ms가 걸렸다. 연결을 받기까지 걸린 시간은 따로 측정하지 않았다. 한 쌍의 실행으로 CPU 배치가 이 차이를 만들었다고 판단할 수 없어 기본 배치는 유지한다. 검산에서 3,600개 예약 슬롯과 서명을 확인했고, 두 실행 모두 `incomplete`로 게시됐다. 양쪽 DB와 VM·디스크를 회수했고 신규 클라우드 자원은 없다. [비교 검산과 서명 지문](../evidence/durable-intake-journal-placement-20261218.json)

### 12월 18일 · Kubernetes 주문 관측기의 준비 상태

`f465c971`의 주문 관측기 배포는 전용 DB 관측 역할을 명시하지 않은 설정의 시작을 거부한다. `2e303f86`의 준비 검사는 등록한 실행에 대해 주 DB를 조회하고, 집계에 필요한 열을 읽을 권한과 주문 변경 권한이 없는지 확인한다. 주문 행 집계 없이 권한을 검사한다. Pod의 시작과 생존 검사는 관측기의 TCP 포트를 확인한다. [배포 설정](../../deploy/kubernetes/order-intake/README.md#주문-대기-지표-추가)

`2e303f86`의 실제 TLS PostgreSQL·Prometheus 통합 시험 16개와 설정 거부 단위 시험 3개가 통과했다. 별도 주문 읽기 계정과 범위를 벗어난 열 권한은 준비 검사에서 거부됐다. mTLS로 조회하던 관측 계정의 등록을 회수하면 준비 검사 실패와 `/metrics`의 `503`을 확인했고, 같은 계정을 재등록하면 복구됐다. 네이티브 시험의 DB와 Prometheus를 회수했으며 실행 결과와 수집 근거의 SHA-256은 각각 `927ba7bac11bbf1861c4f7674488a6bec6759222754ca7a76d6ffd0d51d3431b`와 `c124ca7c8120c05429521ab5fa759200a7e38653884cf759e373513b19888461`다.

전용 ARM64 kind에서는 `2e303f86`의 이미지와 매니페스트를 함께 적용했다. 등록을 회수한 뒤 6.032초에 관측 Pod와 Service EndpointSlice가 모두 준비 상태를 잃었고, 같은 등록을 복구한 뒤 15.289초에 준비 상태가 돌아왔다. 같은 Pod가 재시작 없이 복귀했고 Prometheus에서 지표가 사라졌다 다시 수집됐다. TLS 시험에서 등록한 수집기만 접근할 수 있었다. 최초 시도는 이전 커밋의 매니페스트를 사용했고 감사 API 포트 연결이 끊겨 제외했다. 두 시험의 전용 네임스페이스·노드·임시 이미지 태그를 회수했고 신규 클라우드 자원은 없다. [Pod와 Service 준비 상태 검증](../evidence/kubernetes-intake-observer-readiness-20261218.json)

### 12월 18일 · 주문 관측 요청의 DB 연결 수 제한

`f9e53217`부터 주문 관측기는 수집과 준비 검사마다 읽기 전용 연결 한 개를 사용한다. 접수용·상태 조회용 풀 크기를 각각 8로 넣은 설정으로 열어도 관측기는 풀을 생성하지 않는다. 실제 TLS PostgreSQL·Prometheus 시험 16개에서 관측 범위와 자격 회수·복구를 확인했다. 전용 DB를 회수했고 실행과 수집 기록의 SHA-256은 각각 `1c6dd13d9eaa4b2f5194902d25cf260fcff48c6435e12f59477ef6bf4cfde97f`, `b18e43d203f277ebcfcdf0c505b481e5f0a694d11eb9b7c9e45afe3f49543156`다.

같은 커밋의 이미지와 매니페스트를 전용 ARM64 kind에 적용했다. 관측 로그인에 PostgreSQL 동시 접속 한도 두 개를 적용하고 풀 크기 8개씩이 기록된 비공개 설정을 사용했다. 준비 검사와 mTLS Prometheus 수집이 정상 동작했다. 등록 회수 뒤 7.922초에 Service 대상에서 빠졌고 복구 뒤 14.977초에 같은 Pod가 재시작 없이 다시 준비 상태가 됐다. 시험용 네임스페이스·노드·이미지 태그를 회수했다. [동시 연결 한도에서 관측 검증](../evidence/kubernetes-intake-observer-connection-cap-20261218.json)

### 12월 18일 · 주문 전송 자리 대기 비교

`008542a0`의 부하 시험에 발행기당 동시 전송 수를 정하는 `--intake-writer-slots`를 추가했다. 요청마다 전송 자리를 기다린 시간과 자리를 얻은 뒤 HTTP 전송이 시작되기까지의 시간을 남긴다. 최초 전송 기한은 등록된 예약 시각부터 HTTP 요청 본문 전송까지를 평가한다. [HTTPCore 전송 추적 문서](https://www.encode.io/httpcore/extensions/) · [HTTPX 연결 한도](https://www.python-httpx.org/advanced/resource-limits/)

같은 Sova 소스·보안 패키지·PostgreSQL 실행 파일과 ARM64 Debian VM 템플릿으로 시험을 순서대로 실행했다. 네 발행기의 62.5ms 간격으로 주문 3,600건을 예약했다. 발행기마다 한 자리씩 두는 조건에서는 TLS 연결 하나를, 두 자리 조건에서는 두 연결을 미리 열었다. 두 조건의 등록 부하 지문과 3,600개 예약 슬롯을 각각 검산했다. 기능 시험은 각각 21개를 통과했고, 목적지의 금액과 영수증이 일치했다. 주문 재제출과 상태 조회 실패는 0건이었다.

| 발행기당 전송 자리 | 확정 주문 | 자리 대기 p95 / 최장 | 62.5ms 초과 | 최장 첫 전송 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 한 개 | 3,600건 | 0.04ms / 977.68ms | 57건 | 1,042.238ms | 2,289ms | `FAIL` |
| 두 개 | 3,600건 | 0.03ms / 1.30ms | 15건 | 215.003ms | 2,022ms | `FAIL` |

한 자리 실행에서 가장 늦은 주문은 자리를 얻기까지 801.367ms, 자리 확보 후 전송 계층 시작까지 2.836ms를 기록했다. 두 자리 실행에서 가장 늦은 주문의 자리 대기는 0.064ms였다. 해당 주문의 일지 기록에 187.422ms가 걸렸으며, SQLite 트랜잭션의 커밋 전 구간은 179.539ms였다. 그 구간의 구체적 원인은 추가 확인이 필요하다. 두 자리 실행의 최초 요청 중 새 TCP 연결은 4건에서 관측됐고 이 중 3건이 기한을 초과했다. 두 실행 모두 `incomplete`로 게시됐다. 전용 DB와 VM·디스크를 회수했고 클라우드 자원은 생성하지 않았다. [같은 실행의 대기·서명 검산](../evidence/durable-intake-writer-slot-timing-20261218.json)

### 12월 18일 · 주문 일지 작업자의 실행 대기와 가비지 컬렉션

`2cd93a3c`의 `--measure-intake-journal-worker`로 전용 ARM64 Debian VM에서 두 자리 프로필을 다시 실행했다. 일지 작업자의 첫 트랜잭션 앞뒤에 Linux 실행 큐 누적값을 읽고, 같은 스레드의 Python 가비지 컬렉션과 트랜잭션이 겹친 시간을 기록했다. 두 시간은 겹칠 수 있어 따로 표시한다. 3,600건에서 두 지표를 모두 읽었고 시험 21개를 통과했다. [Linux 스케줄러 통계 문서](https://docs.kernel.org/scheduler/sched-stats.html)

주문 3,600건은 모두 최초 접수·확정됐고 목적지의 금액·영수증과 일치했다. 재제출과 상태 조회 실패는 0건이었다. 13건이 첫 전송 기한 62.5ms를 넘겼고 최장은 188.114ms였다. 가장 늦은 주문의 SQLite 트랜잭션은 162.839ms였으며, 커밋 전 14.002ms와 커밋 148.837ms를 기록했다. 같은 트랜잭션의 스레드 CPU 시간은 162.454ms, 실행 큐 대기는 0.378ms, 가비지 컬렉션과 겹친 시간은 0ms였다. 앞선 두 자리 시험에서는 다른 요청의 커밋 전 구간이 가장 길었다. 두 실행에서 긴 구간이 달랐고, 새 실행은 작업자 계측을 포함했다. 쓰기 정지 상한은 2,137ms였고 부하 서명은 `FAIL`, 실행 상태는 `incomplete`였다. DB와 VM·디스크를 회수했다. [실행·서명·작업자 계측 검산](../evidence/durable-intake-journal-scheduler-20261218.json)

### 12월 18일 · Collector 수신기의 토큰 교체와 회수

`f8384273`의 실제 mTLS Collector·Sova 수신기와 TLS PostgreSQL에서 수신기의 토큰 파일을 원자적으로 교체했다. 새 토큰은 HTTP 200을 받았고 이전 토큰은 403으로 거부됐다. 파일이 없거나 잘못된 값이면 503을 반환했다. 올바른 파일을 복구한 뒤 같은 수신기 프로세스에서 수집을 재개했다. 실제 Collector에서 들어온 출발지 상태 이벤트 세 건과 목적지 이벤트 한 건이 등록 범위에서 조회됐다. OTLP 요청 본문을 읽는 도중 회수된 토큰을 추적·로그 양쪽에서 거부하는 단위 시험도 통과했다. 통합 시험 두 개가 통과했고 시험용 DB와 Collector를 회수했다. [수신기 교체·회수 검증](../evidence/collector-ingress-credential-reload-20261218.json)

### 12월 18일 · 주문 일지의 WAL 페이지 크기 비교

`2f9a2ac4`는 새 전용 일지에서 WAL 페이지 크기를 부하 프로필에 고정하고 실제 생성된 각 발행기의 일지 설정으로 대조한다. 두 실행은 같은 ARM64 Debian 8 vCPU VM 사양, PostgreSQL·소스·예약 간격, 발행기당 전송 자리 두 개와 완전 동기화(`synchronous=FULL`)를 사용했다. 새 주문의 의도·예약·첫 시도를 하나의 트랜잭션으로 기록한 뒤 전송한다. 1KiB와 4KiB 모두 강제 종료 후 일지를 복구했고 관련 단위 시험 108개를 통과했다.

| WAL 페이지 | 확정 주문 | 종료 시점 WAL 용량 합계 | 62.5ms 초과 | 가장 늦은 첫 전송 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 4KiB | 3,600건 | 258.06MiB | 53건 | 501.740ms | 3,736ms | `FAIL` |
| 1KiB | 3,600건 | 88.17MiB | 12건 | 249.117ms | 2,975ms | `FAIL` |

두 실행에서 기능 시험이 각각 21개 통과했고 목적지 금액과 영수증이 일치했다. 주문 재제출과 상태 조회 실패는 0건이었다. 4KiB에서 가장 늦은 주문은 전송 자리를 기다리는 데 334.346ms를 보냈다. 1KiB에서 가장 늦은 주문은 일지 커밋 후 발행기 실행을 재개할 때까지 123.344ms를 보냈다. 전체 주문에서 SQLite 커밋의 p95는 각각 0.30ms와 0.37ms였다. 종료 직전 WAL 용량은 누적 디스크 쓰기량과 따로 본다. 한 쌍의 실행이므로 페이지 크기별 꼬리 지연 차이를 확정하기에는 근거가 부족하다. 기본값은 유지했다. 두 실행 모두 `incomplete`로 기록됐고, DB와 VM·디스크를 회수했다. [실행·예약 슬롯·서명·WAL 검산](../evidence/durable-intake-wal-page-size-20261218.json)

### 12월 18일 · Collector 수신기의 워크로드 등록 회수

`12bd9220`의 수신기는 요청 본문을 받은 뒤 현재 워크로드 등록을 읽는다. 등록이 사라진 워크로드는 HTTP 400으로 거부하고, 그대로 등록된 워크로드는 받는다. 등록 파일이 없거나 다른 테넌트의 파일이 들어오면 HTTP 503을 반환한다. 올바른 등록을 복구한 뒤 같은 수신기가 두 워크로드를 다시 받았다. 본문 수신 중 다른 테넌트 등록으로 바뀌는 경우를 추적·로그 양쪽의 단위 시험으로 확인했고 관련 시험 28개를 통과했다.

`a68774d1`의 실제 mTLS Collector·Sova 수신기와 TLS PostgreSQL 시험 두 개가 통과했다. 출발지 상태 이벤트 세 건과 목적지 이벤트 한 건을 DB에서 읽었다. 시험 결과는 토큰과 워크로드 등록의 회수·복구 영수증을 포함한 원문 다섯 개의 해시를 남긴다. 시험용 DB와 Collector를 정리했고 클라우드 자원은 생성하지 않았다. [등록 회수·복구와 원문 해시](../evidence/collector-ingress-registration-reload-20261218.json)

### 12월 18일 · WAL 비교 실행 순서를 바꾼 재시험

`2f9a2ac4`의 두 WAL 설정에서 페이지 크기를 제외한 등록 프로필, 바이너리, 동기화 설정과 CPU 배치를 대조했다. 4KiB를 먼저 시험한 뒤 1KiB를 먼저 시험하는 순서로 반복했다. 네 VM은 서로 겹치지 않게 실행했고, 각 실행에서 주문 3,600건과 목적지의 금액·영수증이 일치했다. 서명, 서명에 결속된 원문, 3,600개 예약 슬롯과 첫 전송 시각을 다시 검산했다.

| 순서 | WAL 페이지 | 주문 확정 | 62.5ms 초과 | 가장 늦은 첫 전송 | 종료 시점 WAL 합계 | 최초 요청 재제출 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 첫 쌍 1회차 | 4KiB | 3,600건 | 53건 | 501.740ms | 258.06MiB | 0건 | `FAIL` |
| 첫 쌍 2회차 | 1KiB | 3,600건 | 12건 | 249.117ms | 88.17MiB | 0건 | `FAIL` |
| 반복 쌍 1회차 | 1KiB | 3,600건 | 76건 | 822.292ms | 91.08MiB | 1건 | `FAIL` |
| 반복 쌍 2회차 | 4KiB | 3,600건 | 10건 | 165.866ms | 253.22MiB | 0건 | `FAIL` |

1KiB에서 WAL 파일은 두 번 모두 작았다. 지연 순위는 두 쌍에서 뒤집혀 기본 페이지 크기를 변경할 근거가 부족하다. 반복 1KiB에서 가장 늦은 요청은 예약 시각 이후 발행기가 깨어날 때까지 312.532ms, 전송 자리를 얻기까지 410.425ms를 기록했다. 다른 주문 한 건은 접수 대기 기한을 넘겨 HTTP 503을 받았고 재제출 후 확정됐다. 이 실행의 서명은 원문 해시를 포함한 `FAIL`이며, 지연 초과 건수는 원문의 예약·전송 기록에서 별도로 검산했다. 네 실행의 DB와 VM 디스크를 회수했고 신규 클라우드 자원은 없다. [네 실행의 비교 검산](../evidence/durable-intake-wal-order-repeat-20261218.json)

### 12월 18일 · 첫 주문 일지의 커밋 이후 지연 계측

`75884e5d`에서 커밋 완료 후 일지 작업자가 반환하기까지, 작업자가 반환한 뒤 발행기의 이벤트 루프가 결과를 관측하기까지, 관측 뒤 주문 작업이 다시 실행되기까지의 세 구간을 별도로 측정했다. 앞선 4KiB 실행과 같은 VM·PostgreSQL·보안 패키지·등록 부하를 사용했다. 각 구간의 표본 3,600개와 지각 표본에서 세 구간의 합을 검산했다.

| 구간 | p95 | 최장 |
| --- | ---: | ---: |
| 커밋 완료 → 작업자 반환 직전 | 0.29ms | 18.54ms |
| 작업자 반환 직전 → 이벤트 루프의 결과 관측 | 1.17ms | 83.65ms |
| 이벤트 루프의 결과 관측 → 주문 작업 재개 | 0.01ms | 2.89ms |

21개 기능 시험을 통과했고 3,600건을 최초 제출에서 모두 접수·확정했다. 62.5ms 기한을 넘긴 주문은 36건, 가장 늦은 첫 전송은 415.431ms였고 서명은 `FAIL`이다. 가장 늦은 주문에서 SQLite 커밋은 0.090ms, 작업자 반환 직전부터 이벤트 루프의 결과 관측까지는 70.906ms였다. 지각한 36건 중 22건은 첫 제출 시도 시각이 일지에 기록되는 순간 이미 기한을 넘겼다. 앞선 네 실행에서는 같은 조건에 해당하는 주문이 지각 151건 중 71건이었다. 한 번은 네 발행기의 기한 초과 요청이 동시에 남아 있었다. 이 기록만으로 실행 루프와 운영체제 사이에서 지연을 일으킨 원인을 확정할 수는 없다. 시험 DB와 VM 디스크를 회수했다. [지연·예약 슬롯·서명 검산](../evidence/durable-intake-journal-delivery-20261218.json)

### 12월 18일 · 만료된 주문 접수 대기 거부

단위 시험에서 접수 자리가 풀리는 순간의 시각을 750ms 대기 기한 이후로 이동시켰다. 기존 구현은 타이머 콜백보다 대기 중인 주문이 먼저 실행되면 HTTP 202로 접수했다. `4c91bc3b`는 접수 자리를 얻은 직후 같은 절대 기한을 다시 확인한다. 만료된 요청에는 HTTP 503을 반환하고 DB 쓰기 호출 전에 자리를 반환한다. 해당 요청의 쓰기 호출은 0건이며 다음 정상 주문은 HTTP 202로 접수됐다. 주문 접수·클라이언트·일지 관련 단위 시험 122개가 통과했다. 위의 실제 VM 계측은 이 수정이 들어가기 전 `75884e5d`의 실행이다.

수정이 들어간 `bf02094f`로 같은 등록 부하를 전용 ARM64 Debian VM에서 다시 실행했다. 기능 시험 21개가 통과했고 주문 3,600건을 모두 최초 제출에서 접수·확정했다. 목적지 금액과 영수증이 일치했으며 제출 재시도와 상태 조회 실패는 0건이었다. 쓰기 정지 상한은 4,614ms였다. 첫 전송 기한 62.5ms를 36건이 넘겨 서명은 `FAIL`이다. 가장 늦은 주문의 첫 전송은 576.334ms였고, 그중 발행기의 전송 자리 대기는 549.090ms였다. 다른 지각 주문에서 일지 작업자 반환 직전부터 이벤트 루프의 결과 관측까지 최대 150.595ms를 확인했다. 서명과 원문을 대조하고 시험 DB와 VM 디스크를 회수했다. 클라우드 자원은 생성하지 않았다. [수정본의 실제 부하와 서명](../evidence/durable-intake-admission-deadline-20261218.json)

### 12월 18일 · API가 만료된 요청 본문을 처리하지 않도록 보완

콘솔 API와 주문 경로가 공유하는 본문 수신 검사에서 같은 타이머 순서 문제가 재현됐다. 단위 시험에서 만료 직후 본문 수신이 먼저 재개되면 기존 API는 요청을 처리했다. `6f749116`은 각 본문 조각을 받은 직후 원래 기한을 다시 확인한다. 기한 내에 도착한 본문은 핸들러에 전달했고, 만료된 본문은 HTTP 408로 응답해 핸들러에 전달하지 않았다. 본문 크기·길이·권한과 주문 접수 경계를 포함한 단위 시험 45개가 통과했다.

`b76732aa`의 실제 로컬 API 프로세스, 신뢰 CA를 검증하는 HTTPS 인증 서버, 독립 TLS PostgreSQL에서 서비스 시험 4개를 통과했다. 전환과 복귀 승인 이후 API를 각각 재시작하고 저장된 승인으로 계속 실행했다. 별도 승인된 복귀가 끝났고 주문 4건을 독립 DB와 대조했다. HTTP 오류 1건이 기록돼 업무 연속성 자격은 미충족 상태다. 신뢰하지 않는 인증 서버 인증서, 과대·모호한 키 집합과 신뢰하지 않는 DB 인증서도 각각 거부했다. API 프로세스와 DB 파일을 모두 정리했다. [실제 API·인증·복귀 시험](../evidence/request-boundary-native-runtime-20261218.json)

### 12월 18일 · 두 자리와 네 자리의 첫 전송 비교

같은 `bf02094f`와 ARM64 Debian VM 사양, PostgreSQL 바이너리, 4KiB WAL과 62.5ms 예약 간격을 사용했다. 발행기 네 개를 각각 구성했고 발행기당 TLS 전송 자리를 두 개와 네 개로 바꿔 비교했다. 실행은 겹치지 않았다. 두 실행에서 각각 주문 3,600건을 최초 제출에서 접수·확정했고 목적지의 금액·영수증이 일치했다. 재제출과 상태 조회 실패는 0건이었다.

| 발행기당 전송 자리 | 전송 자리 대기 최장 | 62.5ms 초과 | 첫 전송 최장 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 두 개 | 549.09ms | 36건 | 576.334ms | 4,614ms | `FAIL` |
| 네 개 | 2.82ms | 21건 | 259.711ms | 2,364ms | `FAIL` |

네 자리 시험에서 가장 늦은 주문은 일지 작업이 시작될 때까지 154.460ms를 보냈고, 같은 주문의 SQLite 커밋은 0.111ms, 전송 자리 대기는 0.031ms였다. 두 실행의 원문·예약 슬롯·서명을 대조했고, 전용 DB와 VM·디스크를 회수했다. 실행 순서를 바꾼 검증 결과도 아래에 기록했다. [전송 자리 비교와 서명](../evidence/durable-intake-two-four-writers-20261218.json)

### 12월 18일 · 네 자리부터 시작한 전송 자리 재시험

`bf02094f`의 같은 Debian VM 사양·바이너리·4KiB WAL과 등록 부하를 사용하고 네 자리, 두 자리 순으로 반복했다. 원래 비교와 같은 소스와 설정별 부하 지문을 대조했다. 각 실행에서 기능 시험 21개가 통과했고, 주문 3,600건은 확정 후 목적지 금액과 영수증이 일치했다.

| 재시험 순서 | 62.5ms 초과 | 첫 전송 최장 | 전송 자리 대기 최장 | 처음 접수 거부 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 네 자리 먼저 | 24건 | 701.195ms | 32.58ms | HTTP 503 1건 | `FAIL` |
| 두 자리 다음 | 10건 | 171.014ms | 2.69ms | 0건 | `FAIL` |

네 자리 실행의 503은 서버 접수 용량 한도에서 발생했고 같은 주문이 재시도에서 확정됐다. 그 실행에서 새 TCP 연결을 사용한 최초 제출은 14건이었고 모두 첫 전송 기한을 넘겼다. 가장 느린 최초 제출의 TLS 연결에 352.350ms가 걸렸다. 앞선 비교에서는 네 자리의 기한 초과가 적었고 이번 반복에서는 두 자리의 기한 초과가 적었다. 전송 자리 확대의 일관된 개선은 확인되지 않았다. 원문·서명·DB 대조를 검산했고 DB와 VM·디스크를 회수했다. [역순 비교와 TCP·TLS 근거](../evidence/durable-intake-writer-order-repeat-20261218.json)

### 12월 18일 · 관측 수집기의 본문 수신 기한 검사

인증된 Collector 요청의 마지막 본문 조각이 2.5초 수신 기한이 지난 뒤 이벤트 루프에서 먼저 처리되는 경우를 로그·트레이스 단위 시험에서 재현했다. `58ddf96a`는 각 본문 조각을 수신할 때 원래 기한을 검사한다. 기한 내 본문은 변환 단계에 도달했고 기한을 넘긴 본문은 HTTP 408을 반환해 변환과 DB 쓰기로 이어지지 않았다. 관련 단위 시험 63개가 통과했다.

같은 커밋으로 실제 mTLS Collector·Sova 수신기·TLS PostgreSQL 시험 두 개도 통과했다. 등록 제거와 복원, 다른 테넌트 등록 파일의 거부, 토큰 회전과 이전 토큰 거부를 확인했다. 출발지 이벤트 세 건과 목적지 이벤트 한 건을 DB에서 확인했고, 시험 DB와 Collector를 회수했다. [실제 수집·인증 회귀와 원문 해시](../evidence/collector-ingress-deadline-20261218.json)

### 12월 18일 · 새 TLS 연결이 발생한 부하에서 유휴 시간 대조

`bf02094f`에서 발행기당 전송 자리 네 개, 4KiB WAL, 62.5ms 예약과 같은 ARM64 Debian VM 사양을 사용했다. 앞선 역순 비교의 네 자리 실행을 기준으로 발행기와 게이트웨이의 유휴 연결 유지 시간만 5초·5초에서 60초·65초로 늘렸다. 설정별 등록 지문, 네 발행기의 예약 3,600개, 원문 해시와 서명을 검산했다. 두 실행의 주문 3,600건은 확정됐고 독립 목적지의 금액·영수증이 일치했다.

| 발행기 / 게이트웨이 | 최초 제출 시 새 TCP 연결 | 62.5ms 초과 | 첫 전송 최장 | 제출 재시도 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 5초 / 5초 | 14건 | 24건 | 701.195ms | 1건 | 1,267ms | `FAIL` |
| 60초 / 65초 | 12건 | 51건 | 436.164ms | 3건 | 3,542ms | `FAIL` |

연장 실행에서 12건 중 10건이 새 TCP 연결을 사용하면서 기한을 넘겼다. 나머지 지각 41건에서는 새 TCP 연결이 관측되지 않았다. 한 쌍에서 측정한 결과로 유휴 시간 연장이 기한 초과를 줄였다고 판단할 근거는 없다. 양쪽의 시험 DB·VM·디스크를 회수했고 클라우드 자원은 만들지 않았다. [유휴 연결 대조와 서명](../evidence/durable-intake-idle-tls-20261218.json)

### 12월 18일 · 기한이 지난 상위 주문 응답의 처리

`4782fec8`에서 상위 HTTP 응답을 읽고 연결 정리를 마친 뒤 원래 시도 기한을 다시 확인한다. 기한 뒤 도착한 HTTP 200과 404를 각각 미확인으로 처리했다. 전체 완료 대기 예산이 먼저 만료된 경우에도 게이트웨이는 HTTP 503을 반환했고 추가 POST를 호출하지 않았다. 기한 내 응답은 기존 경로로 전달했다. 주문 게이트웨이·부하 클라이언트·일지 관련 단위 시험 127개가 통과했다.

같은 커밋의 독립 HTTPS 서비스와 TLS PostgreSQL에서 접수·전환·재시작·상태 조회를 포함한 기능 시험 21개가 통과했다. 62.5ms 간격으로 예약한 주문 1,440건을 모두 최초 제출에서 접수·확정했고 목적지 금액·영수증이 일치했다. 재제출·상태 조회 실패는 0건이었고 쓰기 정지 상한은 1,297ms였다. 주문 한 건의 첫 전송이 70.033ms를 기록해 같은 실행의 서명은 `FAIL`이다. 예약 슬롯과 증거 서명을 독립 검산했고 전용 게이트웨이·워커·DB를 회수했다. [실제 TLS 전환 시험과 서명](../evidence/durable-intake-upstream-deadline-20261218.json)

같은 `4782fec8`과 62.5ms 간격으로 로컬 macOS에서 주문 수를 3,600건으로 늘렸다. 두 등록 부하를 대조해 프로필 이름과 주문 수만 달라졌음을 확인했다. 기능 시험 21개가 다시 통과했고 주문 3,600건은 모두 최초 제출로 접수·확정됐다. 재제출과 상태 조회 실패는 0건, 쓰기 정지 상한은 1,548ms였다. 첫 전송 기한을 넘긴 주문은 3건이며 최장 182.015ms였다. 가장 늦은 요청에서 SQLite 커밋에 95.639ms가 걸렸다. 짧은 실행에서 기한을 넘긴 요청 한 건은 발행기 예약 콜백의 대기에 67.874ms를 썼다. 긴 실행의 서명도 `FAIL`이다. 전용 게이트웨이·워커·DB를 정리했고 클라우드 자원은 생성하지 않았다. [3,600건의 부하·서명·정리 근거](../evidence/durable-intake-upstream-deadline-sustained-20261218.json)

### 12월 18일 · 상위 응답 기한 수정 뒤 Debian 지속 부하

공개본 `371ca63f`를 전용 ARM64 Debian VM에 고정했다. 62.5ms 간격으로 주문 3,600건을 예약해 모두 최초 접수·확정했고 목적지 금액과 영수증이 일치했다. 기능 시험 21개가 통과했고 재제출과 상태 조회 실패는 0건이었다. 쓰기 정지 상한은 1,256ms였으며 첫 전송 기준은 38건이 넘겨 서명이 `FAIL`이다.

가장 늦은 요청의 첫 전송은 914.557ms였다. 이 요청에서 발행기의 예약 콜백까지 291.304ms, 전송 자리 대기에 565.981ms가 걸렸다. 다른 지각 요청에서는 일지 작업자가 커밋을 마친 뒤 결과를 반환하기 직전까지 615.133ms가 경과했다. 별도 실행에서 진단 계측을 끄고 같은 부하를 측정해 이 구간이 계측에 민감한지 확인한다. 전용 DB·VM·디스크를 정리했고 클라우드 자원은 만들지 않았다. [Debian 지속 부하와 서명](../evidence/durable-intake-upstream-deadline-debian-20261218.json)

### 12월 18일 · 기한 뒤 도착한 잘못된 주문 응답의 처리

응답 본문을 해석하다 오류가 나면 일반 경로의 기한 검사 전에 HTTP 500으로 분류되는 경우를 재현했다. `610924fe`는 이 오류 경로에서도 같은 시도 기한을 확인한다. 기한 뒤의 잘못된 본문은 HTTP 503에 해당하는 미확인 결과로 처리하고, 기한 내의 잘못된 본문은 HTTP 500에 해당하는 응답 오류로 처리한다. 관련 단위 시험 129개가 통과했다.

같은 소스의 실제 TLS 주문 상태·PostgreSQL·Prometheus 시험 16개가 통과했다. 기한이 임박한 주문은 커밋된 검토 상태를 반환했고, 시간이 남은 주문은 재시도를 보류한 뒤 DB에서 접수 상태를 읽었다. Prometheus 관측 역할의 회수와 재등록, 기본 수집 경로 종료 뒤 보조 경로 조회도 검증했다. 사용한 DB와 관측 프로세스를 회수했다. [실제 TLS 주문 상태와 수집 근거](../evidence/upstream-malformed-deadline-native-20261218.json)

### 12월 18일 · 주문 일지의 선택 진단을 켠 실행과 끈 실행 비교

같은 `371ca63f`와 Debian ARM64 VM 사양에서 일지 작업자의 선택 진단 계측만 바꿨다. 양쪽 모두 4KiB WAL, 완전 동기화, 발행기 네 개에 각각 전송 자리 두 개와 62.5ms 예약 간격을 유지했다. 기능 시험은 각 21개 통과했고 주문 3,600건 모두 최초 제출로 접수·확정됐다. 예약 슬롯과 원문 해시, 서명을 검산했고 전용 DB와 VM 디스크를 회수했다.

| 일지 작업자 진단 | 62.5ms 초과 | 첫 전송 최장 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | --- |
| 켬 | 38건 | 914.557ms | 1,256ms | `FAIL` |
| 끔 | 11건 | 153.831ms | 2,178ms | `FAIL` |

진단을 끈 실행에서도 가장 늦은 주문은 예약 후 발행기 실행까지 117.797ms가 걸렸다. 첫 전송 지연과 쓰기 정지 상한은 서로 다른 방향으로 변했다. 한 쌍의 결과로 계측의 인과 효과를 확정할 수 없어 기본 설정과 기한을 유지했다. [예약·서명·지연 비교](../evidence/durable-intake-journal-diagnostics-20261218.json)

같은 소스와 등록 부하로 진단 끔·켬 순서를 한 번 더 실행했다. 네 실행의 원문과 서명을 검산했고, 같은 설정은 등록 지문도 일치했다. 각 실행에서 3,600건이 모두 최초 제출로 확정됐으며 목적지 금액과 영수증이 일치했다.

| 실행 순서 | 62.5ms 초과 | 첫 전송 최장 | 전송 자리 대기 최장 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 반복 1회차 · 끔 | 49건 | 571.062ms | 551.54ms | 1,844ms | `FAIL` |
| 반복 2회차 · 켬 | 24건 | 350.132ms | 13.13ms | 3,158ms | `FAIL` |

첫 쌍에서는 진단을 끈 쪽이, 반복에서는 켠 쪽이 기한 초과가 적었다. 두 쌍에서 전송 자리 대기가 달라졌고, 반복 1회차의 가장 늦은 요청은 그 자리 대기에 551.541ms를 썼다. 네 실행 모두 62.5ms 기준을 충족하지 못해 부하 자격을 발급하지 않았다. DB와 VM 디스크를 모두 회수했고 클라우드 자원은 생성하지 않았다. [실행 순서를 포함한 네 번의 검산](../evidence/durable-intake-journal-diagnostics-reversed-20261218.json)

### 12월 18일 · 이전 계획에 주문·관측·목적지 증거 연결

`610924fe`의 이전 계획 API와 독립 TLS PostgreSQL 세 곳을 사용해 통합 시험 14개를 통과했다. 같은 실행에 결속한 클라이언트 영수증 두 건 중 한 건은 쓰기 차단 구간에 접수됐다. 저장된 주문 금액을 바꾸면 그 실행의 검증이 실패했다. 출발지와 목적지에서 응답을 각각 10건 측정했고 양쪽 모두 오류 없이 기준 시간에 들어왔다.

Azure Blob 객체 한 개와 Key Vault 버전 한 개는 통제된 공급자 입력으로 대조했다. 비용 증거는 합성 견적을 사용해 실제 로컬 TLS 경로에서 발행했다. 모델 평가는 통제 입력에서 정상 응답에 PASS를 기록했고 잘못된 출력과 기한 초과에 FAIL을 기록했다. 실제 Azure 계정·청구 원장·모델 호출의 운영 인수는 별도다. 시험 DB 세 곳을 종료하고 파일을 회수했다. [실행 기준과 원문 해시](../evidence/current-native-program-20261218.json)

### 12월 18일 · 이전 전후 HTTPS 측정의 응답 기한 확인

`8a09443b`는 HTTPS 업무 응답의 신원·내용 검사를 마친 뒤 응답 정리까지 원래 기한에 들어왔는지 확인한다. 제어한 시계에서 기한 직전 응답을 성공으로, 기한 정각과 직후 응답을 오류로 처리했다. 관련 단위 시험 6개가 통과했다.

실제 로컬 HTTPS 서버에 등록된 CA와 전용 Bearer 자격을 사용한 순차·병렬 시험 2개도 통과했다. 응답 환경 불일치, 본문 불일치, 리다이렉트는 오류로 남았고 정상 응답만 성공으로 집계됐다. 8개 시험의 XML SHA-256은 `1ddcb1cf18405b99d926db50e372fde9a0d3119624116896d739a064094f7bf9`다. 이 시험에서 클라우드 자원은 생성하지 않았다.

### 12월 18일 · 콘솔에서 동일 실행의 전후 측정 원문 확인

`aff0556a`에서는 전환 전과 후의 환경, UTC 측정 기간, 각 측정 원문의 SHA-256을 요청·오류 수 옆에서 확인할 수 있다. 실제 Chromium이 Keycloak에 로그인해 로컬 PostgreSQL에 등록한 시험용 서명 근거를 읽었다. 완료 영수증과 첫 전송 기한 초과를 각각 보여 주는 두 화면에서 기간과 해시가 API 응답과 일치했다. 다른 실행의 검증 근거는 미검증으로 표시됐다.

브라우저 시나리오 2개와 콘솔 시험 184개가 통과했다. 전용 DB와 인증 시험 컨테이너 및 네트워크를 회수했다. [브라우저 검증과 원문 해시](../evidence/current-service-level-browser-20261218.json)

### 12월 18일 · 보고서에 지연이 큰 첫 전송 표본 보존

앞선 진단 끔 실행에서 기한을 넘긴 주문은 49건이었다. 전체 서명 원장을 읽어 가장 느린 32건을 계산했더니, 보고서에는 그중 21건이 있었다. 빠진 표본에는 493.715ms가 걸린 전송도 있었다. `0236c953`은 진단 설정과 무관하게 미관측 전송을 먼저 남기고, 관측한 지연은 큰 순서로 최대 32건 보존한다.

수정본의 전용 Debian VM에서 주문 3,600건이 확정됐고 기능 시험 21개가 통과했다. 기한을 넘긴 20건을 원장에서 다시 계산해 보고서의 표본 20건과 순서까지 대조했다. 가장 느린 첫 전송은 188.371ms였고 서명은 `FAIL`이다. 이 실행에서 표본은 최대 보존 건수까지 차지 않았다. 시험 DB와 VM 디스크를 회수했고 클라우드 자원은 생성하지 않았다. [표본 순서와 원장 검산](../evidence/durable-intake-ranked-late-evidence-20261218.json)

`9b432406`의 표본 선택기에 앞선 실제 주문 3,600건의 원장을 다시 넣었다. 지연 49건 중 가장 느린 32건과 순서가 독립 계산과 일치했으며, 이전 보고서에서 빠졌던 11건이 선택됐다. 별도 단위 시험은 전송 시각이 없는 표본을 먼저 보존하고, 지연이 같으면 예약 순서로 정렬하며, 기한에 정확히 맞춘 요청은 초과로 세지 않는지 검사한다. 관련 시험 28개를 통과했다. 이 재구성에는 기존 실행 원문을 사용했다.

### 12월 18일 · 전송 자리 점유와 새 TLS 연결 시간 분리

`dae551da`는 새 전송 요청이 대기열에 들어오는 순간 이미 자리를 쥔 요청 수와, 그 요청들이 자리를 계속 쥔 시간을 별도로 측정한다. 전용 ARM64 Debian VM의 주문 3,600건을 모두 최초 제출로 접수·확정했고 기능 시험 21개가 통과했다. 전체 전송 자리 대기와 기존 요청의 점유 겹침은 각각 3,600건을 검산했다. 양쪽 최댓값은 각각 17.36ms였다.

62.5ms를 넘긴 주문은 20건이며, 그중 들어오는 시점에 전송 자리가 모두 차서 기다린 요청은 0건이었다. 가장 늦은 요청의 첫 전송은 213.488ms였다. 이 요청에서 자리 대기는 0.007ms, 새 TLS 연결은 196.822ms였다. 지각 요청 20건 중 3건에서 새 TCP 연결이 관측됐고 나머지 17건에는 관측되지 않았다. 쓰기 정지 상한은 1,274ms이며 부하 서명은 `FAIL`이다. 앞선 실행에서 관측한 551.541ms의 자리 대기는 이번 실행에서 반복되지 않았다. 시험 DB와 VM 디스크를 회수했고 신규 클라우드 자원은 없다. [자리 대기와 연결 단계의 검산](../evidence/durable-intake-writer-slot-occupancy-20261218.json)

### 12월 18일 · TLS 연결 하나에서 주문 경로 조회 동시 처리

`ae88d3b4`의 주문 게이트웨이와 HAProxy 사이에 CA 및 호스트명 검증을 사용했다. Node.js와 HTTPX로 클라이언트당 TLS 연결 하나에서 두 연속 조회를 비교했다. HTTP/1.1은 첫 요청이 끝난 뒤 두 번째가 도착했고, HTTP/2는 첫 요청을 기다리는 중 두 번째가 같은 연결로 도착했다. HTTPX는 준비 조회 뒤 두 모드 모두 추가 TLS 연결을 만들지 않았다. 두 모드에서 현재 실행과 다른 범위의 조회는 HTTP 403으로 거부됐다. [HTTPX의 HTTP/2 협상과 응답 버전 확인](https://www.python-httpx.org/http2/) · [HAProxy TLS 프로토콜 협상](https://docs.haproxy.org/3.2/configuration.html#5.1-alpn)

이 시험은 제어한 주문 응답으로 연결 재사용과 인증 경계를 확인했다. 지속 주문 부하와 DB 검산은 이 결과에 포함되지 않는다. 시험 리스너와 프로세스를 종료했고 신규 클라우드 자원은 없다. [두 클라이언트의 실행 순서와 검증 기록](../evidence/orders-http2-tls-edge-20261218.json)

`a8108c43`에서 분기한 로컬 시험 코드 `fc0a033a`는 실제 TLS PostgreSQL에서 두 프로토콜을 사용해 쓰기 차단 중의 주문 처리를 검증했다. 미리 연 연결에서 같은 주문을 두 번 동시에 제출했으며 두 응답 모두 같은 접수 ID를 반환했다. 전환 뒤 목적지에는 해당 주문 한 건과 금액 26.01이 보존됐다. 잘못된 실행 ID와 업무 API용 토큰으로 접수하려는 요청도 각각 거부됐다. 두 시험이 통과했고 시험 DB 파일을 회수했다. 62.5ms 지속 부하 및 배포 인수는 별도로 검증해야 한다. [실제 주문 접수·대조 기록](../evidence/orders-http2-durable-intake-20261218.json)

### 12월 18일 · 동일 지속 부하의 HTTP/1.1과 HTTP/2 비교

로컬 비교 코드 `560e89a3`에 HAProxy의 실제 바이너리 지문과 발행기 프로토콜을 등록했다. 두 실행 모두 macOS의 독립 TLS PostgreSQL, 발행기 네 개, 발행기당 미리 연 TLS 연결 한 개와 동시 주문 자리 두 개를 사용했다. 62.5ms 간격으로 각각 3,600건을 예약했고 상태 조회의 프로토콜은 HTTP/1.1로 유지했다. 등록 부하에서 달라진 값이 발행기 프로토콜뿐인지 대조했다.

| 발행기 프로토콜 | 최초 제출로 확정 | 62.5ms 초과 | 첫 전송 최장 | 전송 자리 획득 후 전송 시작까지 최장 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| HTTP/1.1 | 3,600건 | 11건 | 136.273ms | 130.36ms | 1,237ms | `FAIL` |
| HTTP/2 | 3,600건 | 0건 | 52.030ms | 23.83ms | 1,292ms | `PASS` |

기능 시험은 각 22개 통과했고 예약 슬롯과 목적지 금액·영수증, 제출 서명을 독립 검산했다. 두 실행 모두 부하 중 새 TLS 연결이 관측되지 않았고 최초 제출 재시도는 0건이었다. HTTP/2 실행의 프로그램 상태는 `verified`이며 운영 자격은 발급하지 않았다. 실행 순서와 호스트 변동의 영향은 한 쌍으로 확정할 수 없다. 시험 DB와 프로세스를 회수했고 클라우드 자원은 생성하지 않았다. [부하 원장·프로토콜·서명 대조](../evidence/orders-tls-protocol-sustained-20261218.json)

같은 등록 지문으로 HTTP/2, HTTP/1.1 순서로 다시 실행했다. 두 실행에서 주문 3,600건 모두 최초 제출로 확정됐고 기능 시험은 각각 22개 통과했다.

| 반복 순서 | 62.5ms 초과 | 첫 전송 최장 | 전송 자리 획득 후 전송 시작까지 최장 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| HTTP/2 먼저 | 7건 | 179.730ms | 49.17ms | 1,571ms | `FAIL` |
| HTTP/1.1 다음 | 7건 | 157.544ms | 95.69ms | 1,756ms | `FAIL` |

HTTP/2의 가장 늦은 주문은 발행기 예약 콜백이 시작할 때까지 113.978ms, 콜백 뒤 주문 작업이 시작할 때까지 33.698ms를 보냈고 기존 연결을 사용했다. 이번 반복에서는 두 프로토콜 모두 첫 전송 기준을 충족하지 못했다. 서명과 원장을 검산했고 DB를 회수했다. [순서를 바꾼 부하 검증](../evidence/orders-tls-protocol-sustained-reversed-20261218.json)

#### 프로토콜 비교 재실행

로컬 시험 실행기는 선택한 프로토콜, HAProxy 바이너리 SHA-256, HTTP/2 의존성 목록 SHA-256을 계약에 등록한다. 지정한 wheel을 검산한 뒤 각 실행의 임시 디렉터리에서 읽고, HAProxy는 등록 CA로 접수기의 이름과 인증서를 확인한다. 발행기는 준비 조회에서 등록한 프로토콜이 협상되지 않으면 주문을 보내기 전에 중단한다.

```bash
python -m pip download --only-binary=:all: --no-deps --require-hashes \
  --dest "$SOVA_HTTP2_WHEELS" -r examples/qualification/intake-http2-requirements.txt

for protocol in http1 http2; do
  python tests/qualification_native_postgres.py \
    --suite intake --profile sustained-double-rate --intake-edge-protocol "$protocol" \
    --intake-edge-haproxy "$SOVA_HAPROXY" --intake-edge-haproxy-sha256 "$SOVA_HAPROXY_SHA256" \
    --intake-http2-wheels "$SOVA_HTTP2_WHEELS" \
    --intake-clients 4 --intake-writer-slots 2 --prewarm-intake-writers \
    --independent-intake-gateway --capture-intake-client-evidence --intake-program-gate \
    --offload-intake-journal --exclusive-intake-journal-wal --defer-intake-wal-checkpoint \
    --intake-journal-page-bytes 4096 --batch-intake-status \
    --intake-status-start-delay-ms 188 --intake-status-batch-wait-ms 300 \
    --postgres-bin "$SOVA_POSTGRES_BIN" --postgres-sha256 "$SOVA_POSTGRES_SHA256" \
    --initdb-sha256 "$SOVA_INITDB_SHA256" --security-source "$SOVA_SECURITY_SOURCE" \
    --pool-source "$SOVA_POOL_SOURCE" --artifacts "$SOVA_TRIAL_ROOT/$protocol"
done
```

두 실행은 각각 새 결과 디렉터리를 사용한다. 시간 기준을 벗어나면 실행기가 종료 코드 1을 반환한다. 그 경우에도 시험 통과 수, DB 회수 여부와 서명 결과는 각 실행의 `run.json`과 증거에서 확인할 수 있다.

`0f6a3d7c` 실행기로 두 프로토콜에서 각각 주문 1,440건을 62.5ms 간격으로 제출했다. 모든 주문이 최초 제출로 확정됐고, 기능 시험은 각각 21개 통과했다. HTTP/2의 기한 초과는 7건, HTTP/1.1은 5건으로 양쪽 서명이 `FAIL`이다. 등록 부하 지문은 프로토콜을 제외한 나머지 설정이 동일함을 확인했다. 잘못된 프록시 해시를 넘긴 경우 시험 결과 디렉터리를 만들기 전에 거부했고, 정상 시험 DB는 회수했다. [실행기 검증과 서명 기록](../evidence/orders-tls-protocol-runner-20261218.json)

#### 예약 콜백 뒤 작업 시작 대기 비교

같은 Python 3.14 실행 파일을 사용하고, 위 명령의 발행기 프로토콜을 `http2`로 고정한다. `--intake-offer-dispatch queued`와 `--intake-offer-dispatch eager`를 각각 전달하고 결과 디렉터리를 분리한다. 두 방식 모두 예약 시각과 주문 전송 전 원장 커밋을 유지한다. `eager`는 콜백에서 코루틴을 첫 대기 지점까지 시작하므로 콜백 후의 대기 시간을 줄일 수 있다. [Python TaskGroup 설명](https://docs.python.org/3.14/library/asyncio-task.html#asyncio.TaskGroup.create_task)

실행기는 두 시험의 시작 방식과 Python 버전을 등록하며, 시험 클라이언트의 관측값을 대조한다. `client_stage_latency.wake_to_launch`로 콜백 뒤 구간을 비교하고, `first_attempt_uploads_within_interval`과 서명 결과로 62.5ms 제출 기준을 따로 확인한다.

고정본 `c0646465`와 Python 3.14.6을 사용해 Mac에서 예약 뒤 작업을 큐에 넣는 방식, 콜백에서 즉시 시작하는 방식 순으로 실행했다. 두 실행 모두 실제 TLS PostgreSQL과 같은 HAProxy·HTTP/2 설정을 사용했다. 62.5ms 간격의 3,600건이 각각 첫 시도에 접수·확정됐고 목적지 금액과 영수증은 모두 일치했다. 순차 실행과 예약 슬롯, 시작 방식을 제외한 등록 부하의 동일성, 원장에 기록된 전송 시각과 판정 서명을 별도로 검산했다.

| 시작 방식 | 콜백 후 대기 p95 | 콜백 후 최장 대기 | 첫 전송 기한 초과 | 최장 첫 전송 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 큐에 등록 | 0.33ms | 20.94ms | 15건 | 105.968ms | `FAIL` |
| 즉시 시작 | 0.05ms | 1.18ms | 5건 | 114.837ms | `FAIL` |

즉시 시작에서 콜백 후 대기는 줄었고 최장 첫 전송은 길어졌다. 그 요청은 콜백 뒤 0.060ms에 시작했고 원장 커밋 직전까지 72.481ms를 보냈다. 해당 원장 트랜잭션의 전체 스레드 CPU 시간은 0.751ms였다. 이 기록만으로 원장 구간의 대기 원인을 특정할 수 없어 기본 시작 방식과 승인 기준을 유지한다.

기능 시험 21개씩이 통과했다. Python 3.12, 전용 원장 작업자 생략, 클라우드 모드의 명시적 시작 방식은 모두 결과 디렉터리 생성 전에 거부됐다. 두 실행 뒤 프록시·발행기·전용 DB를 정리했고 클라우드 자원을 생성하지 않았다. [부하·서명 검산 기록](../evidence/orders-tls-offer-dispatch-20261218.json)

같은 코드와 등록 부하를 사용해 즉시 시작을 먼저 실행했다. 두 방식 모두 앞선 시험과 각각 동일한 등록 지문을 사용했다. 주문 3,600건씩이 최초 제출로 확정됐고 기능 시험은 각각 21개를 통과했다. 최악값과 집계는 각각의 실행 구간에서 산출했다.

| 반복 실행 순서 | 콜백 후 대기 p95 | 콜백 후 최장 대기 | 첫 전송 기한 초과 | 최장 첫 전송 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 즉시 시작 | 0.04ms | 4.01ms | 3건 | 81.891ms | 1,760ms | `FAIL` |
| 큐에 등록 | 0.20ms | 60.96ms | 7건 | 183.428ms | 1,536ms | `FAIL` |

두 순서에서 즉시 시작의 콜백 후 대기와 기한 초과 건수가 낮았다. 반복에서 즉시 시작의 최장 요청은 전송 자리를 얻은 뒤 헤더 전송이 시작되기까지 71.554ms가 걸렸다. 큐 방식의 최장 요청에서는 헤더 전송 구간에 140.101ms가 걸렸다. 두 요청 모두 시작 당시 다른 주문이 전송 자리를 사용하지 않았고 새 TCP 연결도 관측되지 않았다. 콜백 대기는 줄었지만 두 순서에서 모두 62.5ms 전송 기준을 충족하지 못했다. 양쪽 전용 DB를 회수했고 클라우드 자원은 생성하지 않았다. [순서를 바꾼 반복의 검산 기록](../evidence/orders-tls-offer-dispatch-reversed-20261218.json)

프로토콜 시험에서 전송 자리를 얻은 뒤의 시간을 두 구간으로 기록한다. 첫 구간은 HTTPX 전송 처리기에 진입할 때까지이고, 두 번째는 해당 시점부터 HTTPCore의 연결 시작 또는 기존 연결의 헤더 전송 시작이 기록될 때까지다. 본문이 전송된 요청마다 두 값의 합을 기존 값과 1µs 이내로 대조한다. 제출 기한에는 기존의 본문 전송 완료 시각을 사용한다. [HTTPX 전송 처리기](https://www.python-httpx.org/advanced/transports/#custom-transports) · [HTTPCore 전송 추적](https://www.encode.io/httpcore/extensions/#trace)

`71c26302`에서 기존과 같은 HTTP/2·즉시 시작 부하를 실행했다. 앞선 즉시 시작 시험과 등록 부하 지문이 일치했다. 주문 3,600건 모두 두 시간 구간을 대조했고 최초 제출로 접수·확정됐다. 전송 처리기 진입 전 p95는 0.40ms, 진입 후 실제 전송 시작 추적 지점까지의 p95는 1.59ms였다. 그 두 번째 구간이 가장 긴 주문은 진입 전 0.214ms, 진입 후 68.512ms를 기록했다. 전송 자리를 요청할 때 진행 중인 다른 주문은 0건이었고 새 TCP 연결은 관측되지 않았다.

가장 늦은 주문은 첫 전송까지 128.075ms로, 예약 콜백 시작까지 58.389ms와 첫 원장 기록에 59.181ms를 썼다. 기한 초과는 6건이고 판정은 서명 `FAIL`이다. 직전 네 실행의 기한 초과 30건도 기록된 구간 중 가장 오래 걸린 곳을 기준으로 다시 셌다. 첫 원장 기록 14건, 헤더 전송 전·중 8건, 예약 콜백 전 7건, 콜백 직후 1건이다. 첫 원장 기록이 가장 길었던 14건 중 SQLite 커밋 자체가 일지 세부 구간에서 가장 긴 경우는 3건이었다.

Python 3.14 단위 시험 33개와 실제 TLS 기능 시험 21개가 통과했다. Python 3.12에서는 31개가 통과했고 해당 버전의 작업 시작 조건에 맞지 않는 2개는 제외됐다. 전용 DB를 회수했고 클라우드 자원은 생성하지 않았다. [전송 진입 시간과 원장·서명 검산](../evidence/orders-tls-transport-entry-20261218.json)

### 12월 18일 · 상태 조회 묶음의 원장 읽기 줄이기

`715eaca6`은 한 HTTP 상태 조회에 들어갈 주문과 앞선 제출 기록을 한 번에 읽고, 응답을 저장할 때도 해당 시도와 주문을 한 번에 읽는다. 입력 순서대로 각 주문과 영수증을 대조한다. 시작 기록은 조회를 보내기 전에 커밋하고 결과는 한 트랜잭션으로 커밋한다. 영수증 한 건이 다른 주문에 속하면 앞서 기록한 결과까지 되돌린다. 최초 주문 제출의 원장 기록과 62.5ms 판정 기준도 유지한다.

Python 3.14의 SQLite에서 4KiB 배타적 WAL과 전체 동기화를 사용했다. 배치 크기별로 워밍업을 마친 뒤 160회씩 측정했고 기존·변경·변경·기존 순서로 각각 새 파일을 열었다. 두 건 묶음에서 시작 기록 중앙값은 136~186µs에서 123~132µs, 결과 기록은 134~180µs에서 121~133µs로 바뀌었다. 1·4·8건 조건에서 같은 방향의 개선이 일관되게 나타나지는 않았다. Python 3.14 단위 시험 115개와 Python 3.12 단위 시험 113개를 통과했고, 3.14 기능이 필요한 시험 두 개는 3.12에서 제외됐다.

SQLite의 실제 문장을 추적했다. 32건 묶음의 시작·결과 기록에서 각각 32회였던 읽기가 각각 1회로 줄었다. 원장을 닫아 새 읽기 전용 연결로 열고 모든 영수증을 대조했다.

변경본과 기존본을 순서대로 실행해 같은 등록 지문과 HTTP/2 접점에서 각각 3,600건을 62.5ms 간격으로 제출했다. 각 실행의 기능 시험 21개가 통과했다. 두 실행에서 전체 주문이 첫 시도에 접수·확정됐고, 목적지의 금액·영수증과 원장의 최초 전송 시각, 판정 서명을 검산했다.

| 실행 | 첫 전송 기한 초과 | 최장 첫 전송 | 첫 원장 기록 p95 | 쓰기 정지 상한 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 상태 조회 일괄 읽기 · 먼저 | 13건 | 227.487ms | 2.88ms | 1,432ms | `FAIL` |
| 기존 읽기 · 다음 | 10건 | 135.033ms | 3.05ms | 3,380ms | `FAIL` |

변경본의 최장 요청은 원장 커밋 후 발행기가 실행을 재개하기까지 118.286ms를 썼다. SQL 조회 수 감소는 확인했고 전체 최초 전송 지연 개선은 미확인이다. 두 실행의 전용 DB를 회수했고 클라우드 자원은 생성하지 않았다. [부하·SQLite 문장 수·원장 검산](../evidence/orders-status-journal-batch-reads-20261218.json)

### 12월 18일 · 쓰기 차단 중 독립 검증의 PostgreSQL 왕복 줄이기

직전 두 전환에서 최종 상태 확인과 목적지 활성화 시작 사이에는 각각 580.147ms와 1,224.129ms가 걸렸다. 이 구간에는 차단 중 접수 증거를 독립 계정으로 수집하고 다음 단계의 검증에 제출하는 데 걸린 시간도 포함된다.

`1d99ab4d`는 독립 검증자가 읽기 전용 트랜잭션을 준비하고 등록된 DB 신원, 로그인과 권한을 확인하는 SQL을 묶었다. 제어 DB의 다섯 테이블을 확인할 때 SQL 호출 수는 12회에서 4회로 줄었다. 호스트명 검증 TLS, 새 트랜잭션, 반복 읽기 격리, 테이블 소유권과 직접·간접 쓰기 권한 검사를 유지했다. 실제 TLS·PostgreSQL의 서명·이전 프로그램 시험 14개에서 직접 컬럼 쓰기 권한과 자동 상속이 꺼진 역할의 간접 쓰기 권한을 모두 거부했다. [Psycopg의 여러 고정문 실행](https://www.psycopg.org/psycopg3/docs/basic/from_pg2.html#multiple-statements-in-the-same-query) · [PostgreSQL 역할과 컬럼 권한 검사](https://www.postgresql.org/docs/16/functions-info.html)

같은 로컬 TLS DB에서 기존·변경·변경·기존 순으로 비교했다. 새 TLS 연결이 성립한 뒤 DB 신원·권한 확인에 든 시간만 비교했다. 30ms 조건은 실제 TLS 연결에서 SQL 호출마다 별도 대기를 더한 시험이다.

| 측정 조건 | 기존 중앙값 범위 | 변경 중앙값 범위 |
| --- | ---: | ---: |
| 루프백 TLS, 추가 대기 없음 | 4.50~4.73ms | 2.97~3.56ms |
| SQL 호출당 추가 대기 30ms | 417.31~434.33ms | 140.19~140.95ms |

직전과 같은 등록 부하로 주문 3,600건을 실행했다. 모두 최초 시도에 접수·확정됐고 목적지 데이터와 전송 원장, 서명을 검산했다. 전환 기능 시험 21개가 통과했다. 쓰기 정지 상한은 2,209ms, 최종 상태 확인부터 목적지 활성화 시작까지는 1,052.757ms였다. 이 구간은 앞선 두 실행 범위 안에 있어 로컬 전환 전체가 빨라졌는지는 미확인이다. 첫 전송 14건이 62.5ms를 넘어 부하 판정은 서명 `FAIL`이다. 시험 DB와 관측 서버를 회수했고 새 클라우드 자원은 없다. [권한 검사·왕복 측정·전환 서명](../evidence/fenced-intake-reader-round-trips-20261218.json)

### 12월 18일 · 재개 시 승인된 계획과 컴파일본을 함께 읽기

`39252b9b`는 작업자가 외부 증인과 대조한 권한 상태를 공유 잠금으로 보호하는 동안, 승인된 계획과 컴파일본을 한 트랜잭션에서 함께 읽는다. 양쪽의 테넌트·앱과 등록 지문이 일치하고, 계획 본문이 해당 컴파일본을 참조할 때만 실행 임대 획득으로 넘어간다. 이후 임대와 전송 직전의 권한 재확인은 유지했다.

프로그램의 실제 PostgreSQL 시험 14개가 통과했다. 재개를 기다리는 계획의 컴파일본 저장 행을 시험 DB에서 다른 앱으로 바꾸자 작업자가 실행을 거부했고 권한 상태는 그대로였다. 시험 행을 복구한 뒤에도 목적지 프로필이 바뀌면 목적지 쓰기와 경로 전환은 거부됐다. 쓰기 정지 기한 재확인, 시간 증거의 계획 결속, 기한이 지난 실행의 보류를 검사한 회귀 시험 5개도 통과했다.

기존 `61aa597a`와 변경본을 각각 독립 루프백 TLS PostgreSQL에서 실행했다. 작업자가 임대를 요청하기 전까지 명시적으로 실행한 SQL은 17회에서 6회로 줄었다. 테넌트 설정을 한 트랜잭션 수와 재사용 연결을 초기화한 횟수는 각각 4회에서 1회로 줄었다. 같은 구간의 관측 시간은 기존 13.037ms, 변경 9.072ms였다. 두 실행 모두 실제 전환을 완료했으며, 시간 차이는 한 쌍의 로컬 실측 범위다.

직전과 같은 등록 부하를 사용한 별도 실행에서 3,600건 모두 최초 시도에 접수·확정됐고 전환 기능 시험 21개를 통과했다. 목적지 금액과 영수증, 원장의 예약 슬롯과 판정 서명을 검산했다. 쓰기 정지 상한은 1,955ms였고 첫 전송 14건은 62.5ms 기한을 넘어 부하 판정이 서명 `FAIL`로 남았다. 시험 DB를 회수했고 신규 클라우드 자원은 없었다. [작업자 SQL 호출과 지속 부하 검산](../evidence/handoff-witnessed-plan-read-20261218.json)

### 12월 18일 · 공유 TLS 연결이 끊긴 뒤 두 주문 복구

로컬 시험 코드 `b9f24745`에서 출발지 쓰기를 차단한 동안 HTTP/2의 같은 TLS 연결로 서로 다른 주문 두 건을 제출했다. 두 건이 실제 PostgreSQL에 접수된 시점에 시험 HAProxy를 종료해 응답이 고객에게 도달하지 않게 했다. 접수 게이트웨이와 DB는 유지했다.

교체한 TLS 접점에서 두 주문을 다시 제출해 접수 ID가 각각 처음과 같은지 대조했다. 목적지 전환 뒤 두 주문이 각각 한 번만 확정됐고 주문 금액도 일치했다. 이 장애 시험 한 건이 통과했으며 전용 게이트웨이·프록시·DB를 정리했다. [응답 유실과 목적지 주문 대조](../evidence/orders-http2-lost-ack-20261218.json)

### 12월 18일 · 실제 지표 수집과 이전 완료를 같은 계획에서 확인

`67c1bee2`에서 실제 mTLS Prometheus 관측이 목적지 활성화와 안정화 영수증에 각각 남았다. 목적지 수집이 끊겼을 때는 이미 바뀐 주문 경로를 유지하면서 안정화를 보류했다. 복구 뒤 새 지표와 HTTPS 주문 전후 측정, 목적지 DB에서 대조한 주문 2건의 서명을 사용해 완료했다. 보안 보류 해제 뒤에는 지표까지 새로 수집해야 완료 상태를 다시 표시했다. [검증 범위와 근거](same-run-qualification-2026-12-07.md#12월-18일-동일-계획의-관측과-실제-이전-완료)

### 12월 18일 · 쓰기 차단 중 양쪽 PostgreSQL 지문 동시 확인

`339f72ec`은 쓰기가 차단된 출발지와 목적지에 각각 읽기 전용·반복 읽기 세션을 열어 최종 지문과 시퀀스를 동시에 읽는다. 양쪽 검사 결과를 받은 뒤 기존 기준으로 비교한다. 실제 TLS 회귀에서 두 DB 세션이 동시에 열려 있음을 확인했다. 대상 주문 금액이나 시퀀스 값이 바뀌면 비교가 통과하지 않았다. PostgreSQL 회귀 334개와 연결 풀 단위 시험 7개가 통과했다. 실제 모델과 Harbor가 필요한 PostgreSQL 회귀 11개는 이 실행에서 제외됐다.

독립 TLS PostgreSQL 두 대에 각각 3개 테이블과 테이블당 12,000행을 두고 순차·동시 방식의 실행 순서를 바꿔 각각 네 번 측정했다. 각 실행의 중앙값은 대조 다섯 번에서 계산했다.

| 연결 조건 | 순차 중앙값 범위 | 동시 중앙값 범위 |
| --- | ---: | ---: |
| 로컬 TLS | 71.10~74.91ms | 38.68~43.36ms |
| 로컬 TLS, 각 연결 시작에 30ms 대기 추가 | 136.25~149.92ms | 72.53~74.76ms |

같은 62.5ms 등록 부하와 HTTP/2 접점으로 기준본과 변경본을 한 번씩 실행했다. 양쪽 모두 3,600건이 최초 시도로 접수·확정됐고, 목적지의 금액과 영수증이 일치했다. 기능 시험은 각각 21개 통과했다.

| 실행 | 최종 상태 확인 단계 | 쓰기 정지 상한 | 최초 전송 기한 초과 | 최장 최초 전송 | 부하 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 순차 · 기준본 | 32ms | 1,368ms | 5건 | 102.359ms | `FAIL` |
| 동시 · 변경본 | 37ms | 1,893ms | 6건 | 232.141ms | `FAIL` |

큰 표를 대조한 별도 시험에서는 해당 작업 시간이 줄었다. 지속 부하 한 쌍에서는 전체 쓰기 정지 개선을 확인하지 못했다. 변경본의 가장 늦은 주문은 예약 콜백까지 176.153ms, 첫 원장 기록에 추가 41.452ms를 썼으며 기존 TLS 연결로 전송했다. 두 조건의 예약 슬롯과 서명, 독립 DB 결과를 검산했다. 전용 DB와 접수·전환 프로세스를 회수했고 신규 클라우드 자원은 없다. [지문 실측과 지속 부하 검산](../evidence/parallel-final-postgres-digests-20261218.json)

### 12월 18일 · 보존 백업 복구와 실제 목적지 활성화

`5a63df67`에서는 보존 저장소의 출발지 범위를 승인된 이전 계획에 먼저 등록했다. 복구 증거가 빠진 상태에서는 원본의 쓰기와 주문 경로가 유지됐다. 별도 리허설 PostgreSQL에서 암호화된 백업을 발행하고 원본과 로컬 사본을 제거했다. 버전 고정 HTTPS 저장소에서 복구해 목표 시점의 주문 두 건을 확인했고 이후 주문 한 건은 제외했다. 복원본 쓰기도 차단됐다.

독립 검증자가 같은 계획과 실행에 복구 결과를 서명했다. 감사 역할의 제출은 거부됐고 검증 역할의 제출만 수용됐다. 결과를 받아 목적지 쓰기와 경로를 전환했으며 활성화 판정 영수증의 증거 지문이 복구 서명과 일치했다. 실제 주문 HTTPS에서 전환 전후 같은 주문 영수증을 확인했다. 복구는 별도의 합성 리허설 데이터로 수행했다. 이 계획의 실측은 목적지 활성화와 기존 주문 조회까지다.

로컬 프로그램 시험 15개를 통과했고 독립 TLS PostgreSQL과 Versity 저장소·볼륨을 회수했다. 같은 시험 모음의 별도 계획에서는 실제 Prometheus 관측과 안정화를 재검증했다. [복구 증거·활성화 판정·자원 회수 기록](../evidence/retained-restore-handoff-20261218.json)

### 12월 18일 · 개인 AWS·GCP 이전 시험의 청구 재확인

12월 16일에 실행하고 자원을 정리한 732초 시험의 UTC 청구 기간을 다시 조회했다. AWS 개인 계정 신원을 확인했다. 실행 비용 할당 태그가 비활성이었고, 해당 EC2 한 대의 자원별 Cost Explorer 조회는 권한이 거부됐다. GCP에서는 현재 조회 가능한 상세 청구 내보내기 데이터셋이 없었다. 두 공급자 금액은 계속 미확인으로 유지한다. 청구 설정을 변경하거나 클라우드 자원을 만들지 않았다. [AWS 자원별 비용 조회](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_GetCostAndUsageWithResources.html) · [GCP 청구 내보내기 설정](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-setup) · [범위를 검증한 조회 기록](../evidence/retained-restore-handoff-20261218.json)

### 12월 18일 · 같은 이전 실행에서 복구와 안정화 검증

`c53c3153`에서 전용 HTTPS 저장소의 암호화 백업을 별도 PostgreSQL로 복원했다. 등록한 합성 리허설 데이터의 목표 시점 주문 두 건을 복구했고 이후 한 건을 제외했다. 복구 서명이 빠지면 출발지 쓰기가 유지됐다. 서명 제출 뒤에는 활성화와 안정화 판정이 모두 같은 복구 증거 지문을 기록했다.

같은 계획에서 실제 mTLS Prometheus와 인증된 HTTPS 주문을 사용했다. 전환 전 출발지와 전환 후 목적지에서 업무 요청 10건씩을 보냈고 모두 500ms 이내에 성공했다. 별도로 주문 두 건을 독립 DB에서 대조했고, 쓰기 정지 중 접수한 한 건이 전환 뒤 확정됐다. 관측된 쓰기 접수 정지 상한은 6,818ms였다. 목적지 지표가 빠지면 안정화가 멈췄고, 지표를 다시 확인한 뒤 작업자가 `HANDOFF_COMPLETE`까지 진행했다. 이후 열린 보안 보류를 해제했을 때 지표와 주문 근거만 갱신하면 기존 복구 서명으로 완료 판정을 다시 얻을 수 없었다.

첫 실행은 Prometheus 스크레이프가 늦게 반영되면서 시작 조회와 이력의 카운터가 달라 `UNKNOWN`으로 끝났다. 이후 재시험에서는 조회 기준 시각을 고정하고 스크레이프가 반영될 시간을 1초 줬다. 비교 규칙과 실제 수집 시점의 만료 검사는 유지했다. 실제 로컬 프로그램 시험 15개, 실제 지표 회귀 시험 2개, 단위 시험 43개가 통과했다. 전용 DB와 복구 저장소 및 볼륨을 회수했다. 복구에는 별도의 합성 리허설 데이터를 사용했고 클라우드 자원은 만들지 않았다. [실행·판정·정리 기록](../evidence/restore-stabilization-same-run-20261218.json)

### 12월 18일 · 같은 실행에서 감사 기록 복구까지 검증

`78034dfe`에서는 보존 백업 복구에 사용한 별도 PostgreSQL에서 등록 범위의 감사 기록 두 건을 대조했다. 다른 고객 범위와 목표 시점 이후의 기록은 제외됐다. 복구 DB에 출발지 감사 자격과 다른 클라이언트 인증서로 접속하면 거부됐고, 복구 감사자의 원본 감사 테이블 직접 조회·변경도 거부됐다.

감사 기준본을 봉인한 뒤 같은 계획에 등록하고 목적지 복원본을 수집했다. 복구 서명만 제출했을 때는 출발지 쓰기와 경로가 유지됐다. 별도 감사 검증자가 서명한 뒤 목적지 활성화와 안정화 영수증에 두 증거의 지문이 모두 기록됐다. 보안 보류 해제 뒤 새 주문·지표로 갱신해도 이전 복구·감사 증거는 다시 사용할 수 없었다.

전환 전후 HTTPS 업무 조회 각각 10건은 500ms 이내에 성공했고 쓰기 정지 중 접수한 주문 한 건이 전환 뒤 확정됐다. 쓰기 접수 정지 상한은 7,763ms였다. 로컬 프로그램 시험 15개를 통과했고 DB·보존 저장소·볼륨을 회수했다. 클라우드 제공자 감사 로그의 수집 범위는 `UNKNOWN`이며 이 실행에서 외부 자원을 생성하지 않았다. [감사·업무 복구 및 판정 영수증](../evidence/audit-restore-stabilization-20261218.json)

### 12월 18일 · 최종 복제 확인에서 출발지 연결 재사용

`7a476a64`는 쓰기 차단 뒤 출발지 복제 계정의 권한, 발행 범위, 슬롯, 최종 WAL 위치를 같은 관리 연결에서 확인한다. 자동 커밋으로 슬롯의 현재 위치를 계속 읽는다. 시퀀스와 업무 데이터가 일치한 뒤에만 복제 자원을 정리한다. 호스트명 검증 TLS와 전용 복제 계정을 사용한 별도 회귀에서 최종 복제 작업의 출발지 연결 요청은 7회에서 5회로 줄었고 목적지는 각각 4회였다. 쓰기 차단 후 복제 계정의 연결 권한을 회수하자 최종 복제 확인이 멈췄고 발행·슬롯·구독이 보존됐다. [PostgreSQL 복제 슬롯의 확인 위치](https://www.postgresql.org/docs/17/view-pg-replication-slots.html)

같은 HTTP/2 접점과 등록 부하를 사용해 각각 3,600건을 62.5ms 간격으로 제출했다. 두 실행 모두 기능 시험 21개를 통과했고, 전체 주문이 최초 시도로 접수·확정됐다. 금액·영수증과 원장의 실제 전송 시각을 독립 검산했다.

| 실행 | 최종 복제 단계 | 쓰기 정지 상한 | 첫 전송 기한 초과 | 최장 첫 전송 | 서명 |
| --- | ---: | ---: | ---: | ---: | --- |
| 기준본 | 143ms | 1,810ms | 9건 | 169.101ms | `FAIL` |
| 연결 재사용 | 156ms | 1,707ms | 9건 | 305.300ms | `FAIL` |

변경본의 가장 늦은 주문은 첫 원장 기록에서 201.779ms를 보냈다. 그중 SQLite 커밋 구간은 115.089ms, 커밋 후 발행기가 실행을 재개하기까지는 85.720ms였다. 양쪽 기한 초과 18건 중 기록된 가장 긴 구간이 첫 원장 기록인 건은 8건, 예약 콜백 시작 전인 건은 7건이었다. 최종 복제 단계나 최초 전송 지연이 개선됐다는 근거는 이 한 쌍에서 얻지 못했다. 두 실행의 전용 DB와 시험 프로세스를 회수했고 클라우드 자원은 생성하지 않았다. [등록 부하·저장 기록·서명 검산](../evidence/postgres-final-checkpoint-connection-20261218.json)

### 12월 18일 · AWS에서 GCP로 옮길 때 쓰기 정지 계약 확인

`e050d481`에서 개인 AWS의 EC2 출발지와 GCP Compute Engine 목적지를 준비했다. 최초 읽기 점검은 AWS의 EC2 Instance Connect 서비스 연결 역할이 없어 중단됐다. 실제 실행은 전용 임시 역할을 사용했고 두 PostgreSQL을 같은 계획의 사설 TLS 경로로 연결했다. 제어 DB와 주문 발행기는 로컬에서 실행했다. [AWS 서비스 연결 역할](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/eice-slr.html)

주문 3,600건을 62.5ms 간격으로 보내는 조건을 등록했다. 작업자는 출발지 쓰기 차단과 최종 데이터 대조를 확인했다. 원장의 마지막 상태는 `SAFE_HOLD`였고 사유는 `cutover_budget_expired_before_activation`이었다. 계약의 쓰기 접수 정지 상한은 5초였다. 원장은 출발지의 소유권을 유지했고 목적지 활성화에 들어가지 않았다. 시험 21개 중 20개가 통과했다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다. 이번 실행에서는 5초 초과를 확인했으며 각 단계의 정확한 경과 시간은 기록되지 않았다.

실행기 정리 후 같은 시험 범위를 독립적으로 조회했다. AWS 인스턴스·볼륨·접속 엔드포인트·VPC와 관련 네트워크 자원, GCP 인스턴스·디스크·방화벽·네트워크가 모두 0개였다. AWS 서비스 연결 역할과 두 로컬 접속 키도 사라졌다. [실환경 판정과 독립 정리 조회](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

`c0bae352`는 이전 작업자가 보류를 반환하면 현재 원장 상태와 확인된 단계별 경과를 제어 DB에서 읽어 시험 증거로 남긴다. 완료 영수증과 별도로 저장하고 실행 보고서가 지문을 기록한다. 실제 로컬 TLS PostgreSQL의 예산 회귀 5개를 통과했다. [검증 결과](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

`f1069905`에서 서명 검증을 사용하는 발행 시험도 운영 카탈로그와 같은 관리자 연결 풀을 사용하도록 맞췄다. 이전 시험은 풀 사용 옵션을 받았으나 서명 경로에서 풀을 지나지 않았다. 작성자 접근 거부와 독립 검증에는 별도의 자격과 연결을 계속 사용한다. 같은 로컬 부하에서 기준과 수정본 모두 주문 360건을 대조해 서명 `PASS`를 받았다. 수정본은 관리자 연결 요청 70회에 새 연결 4개를 열었다. 한 쌍의 로컬 시험에서 쓰기 정지 상한은 각각 2,450ms와 1,462ms였다. [로컬 연결 재사용과 서명 결과](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

`788ec6dc`에서 같은 AWS→GCP 3,600건 조건으로 재시험했다. 작업자는 활성화 전까지 관리자 연결 4개를 열었고 다시 `SAFE_HOLD`로 멈췄다. 쓰기 접수 정지 시작을 기준으로 출발지 펜싱 확인 1,569ms, 최종 복제 반영 확인 7,471ms, 최종 데이터 대조 확인 8,331ms, 보류 기록 10,764ms였다. 펜싱 확인과 최종 복제 반영 확인 사이에서 5초 한도를 넘겼다. 이 구간에는 WAL 진행 확인, 시퀀스와 행 대조, 복제 자원 회수와 확인이 포함된다. 내부 작업별 소요 시간은 아직 분리되지 않았다.

두 번째 실행도 목적지 쓰기를 열지 않았고 완료 서명을 발행하지 않았다. 제어 DB의 보류 진단과 원장의 지문을 대조했다. 재시험에 생성한 AWS·GCP 자원은 독립 조회 결과 모두 0개였고 AWS 임시 역할과 로컬 접속 키도 회수했다. [재시험의 단계별 시각과 회수 증거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · AWS→GCP 최종 복제 내부 계측

`33138c7e`에서 최종 복제 반영과 재확인에 걸린 시간을 여덟 구간으로 나눠 기록했다. 로컬 TLS PostgreSQL 시험에서 여덟 구간을 모두 관측했고 전환 중 읽기 자격을 회수하면 실행을 중단했다. 이 계측은 검증 실행에서만 활성화했다. [로컬 시험과 실제 계측 기록](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 연결하고 주문 3,600건을 62.5ms 간격으로 예약했다. 제어 DB 기준으로 쓰기 접수 정지를 시작한 뒤 출발지 쓰기 차단 확인까지 1,638ms, 최종 복제 반영 확인까지 7,180ms, 최종 데이터 대조 확인까지 8,026ms가 걸렸다. 5,000ms 한도를 넘겨 목적지를 활성화하기 전에 `SAFE_HOLD`로 멈췄다. 해시 체인을 검증한 실행 원장은 소유권이 출발지에 남았음을 확인했다. 시험 21개 중 20개가 통과했고 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.

| 작업자 내부 구간 | 경과 |
| --- | ---: |
| 출발지 펜싱 확인 | 375.763ms |
| 복제 등록 확인 | 448.808ms |
| WAL 반영 확인 | 58.694ms |
| 시퀀스 복사 | 746.982ms |
| 복제 해제 전 데이터 대조 | 775.673ms |
| 복제 해제 | 635.031ms |
| 데이터 대조 재확인 | 778.100ms |
| 복제 해제 재확인 | 502.701ms |

데이터 대조 두 번에 합계 1,553.773ms, 복제 해제와 재확인에 합계 1,137.732ms가 걸렸다. 여덟 구간의 합계는 4,321.752ms다. 제어 DB가 측정한 쓰기 정지 구간에는 명령 제출, 확인 기록과 작업 사이의 시간이 함께 들어간다. 다음 실측에서는 기존 검증 순서를 유지한 채, 각 데이터 대조에서 출발지와 목적지 쿼리의 대기 시간을 따로 확인한다.

AWS와 GCP의 이번 시험 자원 및 AWS 임시 역할을 회수했다. 종료 후 독립 조회로 잔여 자원 0개와 로컬 접속 키 제거를 확인했다. [실행·원장·독립 정리 증거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 쓰기 정지 중 PostgreSQL 대조와 시퀀스 복원의 왕복 줄이기

`ca9323b5`는 출발지와 목적지의 기존 읽기 전용 스냅샷에서 데이터 지문을 계산한다. 기존의 자원 소유권 검사, 복제 해제 전 대조, 해제 후 재확인, 쓰기 정지 5초 상한을 적용했다. 시퀀스 복원은 하나의 목적지 트랜잭션에서 기존 SQL 실행 순서를 유지하면서 묶어 전송한다. [PostgreSQL 트랜잭션 격리](https://www.postgresql.org/docs/17/sql-set-transaction.html) · [Psycopg 파이프라인](https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html)

서로 다른 두 로컬 mTLS PostgreSQL에서 같은 합성 데이터와 시퀀스로 `d89964d3`과 `ca9323b5`을 각 다섯 번 비교했다. 테이블 3개에 각각 1,000행이 있었고, 첫 값을 사용한 시퀀스와 사용하지 않은 시퀀스를 함께 대조했다. 결과 지문은 모두 일치했다. 핵심 시험 335개와 TLS 복제 시험 1개가 통과했고 핵심 시험에서 11개를 건너뛰었다. 전용 DB를 모두 회수했다.

| 구간 | 대상 | libpq Query·Sync 전송 횟수 |
| --- | --- | ---: |
| 데이터 대조 1회 | 출발지 | 11 → 9 |
| 데이터 대조 1회 | 목적지 | 11 → 9 |
| 시퀀스 복원 | 출발지 | 6 → 6 |
| 시퀀스 복원 | 목적지 | 8 → 4 |

동일한 개인 AWS EC2→GCP Compute Engine 구성에서 주문 3,600건을 62.5ms 간격으로 예약했다. 제어 DB에서 쓰기 접수 정지 시작부터 최종 복제 반영 확인까지 6,789ms, 최종 데이터 확인까지 7,517ms를 기록했다. 기준 재시험은 각각 7,180ms와 8,026ms였다. 작업자 내부 시퀀스 복사 시간은 746.982ms에서 534.624ms로, 데이터 대조 두 번의 합계는 1,553.773ms에서 1,304.241ms로 줄었다. 각 버전을 한 번씩 실환경에서 관측한 값이다.

| 제어 DB에 기록된 단계 | 기준 `33138c7e` | 개선 `ca9323b5` |
| --- | ---: | ---: |
| 출발지 펜싱 확인 | 1,638ms | 1,691ms |
| 최종 복제 반영 확인 | 7,180ms | 6,789ms |
| 최종 데이터 확인 | 8,026ms | 7,517ms |
| 보류 기록 | 10,416ms | 9,948ms |

5,000ms 계약을 충족하지 못해 실행은 목적지 활성화 전에 `SAFE_HOLD`로 멈췄다. 원장의 해시 체인과 출발지 소유권 보존을 확인했다. 시험 21개 중 20개가 통과했다. 전체 주문 대조와 완료 서명은 생성되지 않았다. 다음 실측에서는 출발지 펜싱부터 복제 해제 확인까지 사용하는 관리자 세션과 쿼리 대기 시간을 함께 기록한다. 이번 AWS·GCP 전용 자원, 임시 AWS 역할과 로컬 접속 키는 회수했다. [시간·원장·독립 자원 정리](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 쓰기 차단 확인과 복제 해제 후 검증의 왕복 줄이기

`de2d9a1a`는 복제 해제 뒤 데이터 지문과 복제 카탈로그를 DB마다 하나의 읽기 전용 트랜잭션에서 확인한다. 데이터는 복제 해제 전에 대조하고, 해제 뒤에도 읽는다. 별도의 최종 검증은 두 DB에서 새 스냅샷을 읽는다. 실제 TLS PostgreSQL에서 복제 해제 후 확인과 별도 최종 검증이 단계마다 DB당 한 연결을 사용했다. 등록된 publication이 남아 있으면 복제 반영을 확인할 수 없었고, 복제 확인 후 변경된 데이터도 별도 최종 검증에서 거부됐다.

`163f33ff`는 출발지 쓰기 권한, 접속 권한, 시퀀스 권한, 열린 세션, 준비된 트랜잭션, 등록 외 쓰기 역할과 테이블 구조를 같은 읽기 전용 트랜잭션에서 묶어 조회한다. 각 결과를 받기 전에는 펜싱을 확인하지 않는다. 같은 로컬 mTLS PostgreSQL에서 다섯 번 비교한 결과, libpq의 `Query`·`Sync` 전송 경계는 매회 8회에서 3회로 줄었다. 정상 결과의 지문이 일치했고 열에만 부여한 쓰기 권한과 다른 역할을 통해 얻은 쓰기 권한은 모두 확인을 막았다. [Psycopg 파이프라인](https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html)

같은 소스로 같은 등록 부하를 로컬 TLS PostgreSQL 세 프로세스에서 실행했다. 제어 DB가 목적지 활성화와 경로 변경을 확인했고, 해시 체인을 검산한 실행 원장에서도 목적지가 소유권을 가진 `ROUTE_CONFIRMED`를 확인했다. 3,600건이 접수·확정됐고 목적지의 금액과 영수증이 3,600건 모두 일치했다. 쓰기 정지 상한은 973ms였다. 기능 시험 21개가 통과했다. 첫 전송은 3,594건이 62.5ms를 충족했고 6건이 초과해, 검산한 Ed25519 서명의 부하 판정은 `FAIL`이다. 최장 첫 전송 224.128ms 중 206.927ms는 발행기의 타이머 콜백을 기다린 시간이었다. 늦은 여섯 요청에서 새 TCP 연결은 관측되지 않았다. 로컬 전용 DB를 제거했다.

개인 AWS EC2→GCP Compute Engine의 사설 TLS 경로에서 주문 3,600건을 62.5ms 간격으로 예약했다. 쓰기 정지 계약은 두 실행 모두 5,000ms다. 제어 DB가 기록한 쓰기 정지 시작 기준 시각을 비교했다.

| 단계 | 기준 `ca9323b5` | 개선 `163f33ff` |
| --- | ---: | ---: |
| 출발지 펜싱 확인 | 1,691ms | 1,444ms |
| 최종 복제 반영 확인 | 6,789ms | 5,810ms |
| 별도 최종 데이터 확인 | 7,517ms | 6,497ms |
| 보류 기록 | 9,948ms | 8,877ms |

작업자 계측에서 최종 복제 작업 중의 출발지 펜싱 재확인은 315.200ms에서 168.932ms로 줄었다. 복제 해제 후 데이터와 카탈로그를 따로 읽었을 때는 합계 1,145.154ms였고, 같은 트랜잭션에서 읽을 때는 684.692ms였다. 이후 별도 최종 검증의 새 스냅샷 조회는 616.413ms였다. 실환경 버전별 한 번의 관측이므로 변동 폭은 확인하지 못했다.

두 실행 모두 목적지를 활성화하기 전에 `SAFE_HOLD`로 멈췄다. 개선 실행의 해시 원장에서 출발지 소유권과 펜싱 유지, 목적지 활성화 불가를 확인했다. 시험 21개 중 20개가 통과했고 전체 주문 대조와 완료 서명은 생성되지 않았다. AWS와 GCP에서 이번 시험이 만든 자원은 독립 조회로 모두 0개였고, AWS 임시 역할과 로컬 접속 키를 회수했다. [동일 조건 실측·원장·자원 정리](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 쓰기 차단과 복제 해제의 왕복 줄이기

`5c282c5d`는 등록된 발행·슬롯·읽기 계정의 조회를 묶었다. 목적지 구독을 비활성화하고 슬롯 연결을 끊는 두 명령은 함께 커밋하며, 구독 삭제는 이후 별도 명령으로 수행한다. 출발지 슬롯은 소유 범위와 활성 상태를 다시 확인한 뒤 제거한다. [PostgreSQL 구독 삭제 동작](https://www.postgresql.org/docs/17/sql-dropsubscription.html)

`f92a89bf`는 접수 정지의 읽기 계정·테이블 구조·등록 외 쓰기 권한을 한 출발지 연결에서 확인한다. 실제 쓰기 권한 철회를 한 트랜잭션으로 끝내고, 커밋 후 등록된 앱 세션을 종료한다. 종료 확인은 같은 연결에서 각각 새 트랜잭션으로 수행한다. 로컬 mTLS PostgreSQL에서 동일한 세 테이블과 등록된 읽기 계정으로 다섯 번씩 비교했다. 기존 앱 세션이 실제로 끊겼고 발행·슬롯·구독이 정리됐다.

| 구간 | 대상 | libpq Query·Sync 전송 횟수 |
| --- | --- | ---: |
| 접수 정지 | 출발지 | 9 → 5 |
| 권한 철회·기존 세션 종료 | 출발지 | 11 → 5 |
| 복제 해제 | 출발지 | 7 → 6 |
| 복제 해제 | 목적지 | 4 → 3 |

`fa3a5c3f`는 출발지 복제 등록과 목적지 구독 조회를 겹쳐 실행한다. 시퀀스 복사 전에도 출발지의 정의·현재 값과 목적지의 정의를 각 피어에서 함께 읽는다. 검사가 모두 끝난 뒤 체크포인트 또는 시퀀스 쓰기를 실행한다. 실제 TLS 시험에서 시퀀스 설정이 다르면 목적지 값을 바꾸지 않고 복제 자원을 유지했다. 전체 로컬 핵심 시험 335개와 TLS 복제 시험 1개가 통과했고 핵심 시험 11개를 건너뛰었다. 전용 DB를 회수했다.

로컬 두 TLS PostgreSQL에서 SQL 실행 요청마다 30ms 지연을 더해 다섯 번씩 비교했다. 등록 확인 중앙값은 153.598ms에서 101.793ms로, 시퀀스 복사는 224.656ms에서 187.124ms로 줄었다. 매번 실제 PostgreSQL에서 복제 반영과 해제 후 대조를 확인했다. 이 지연은 로컬 비교에만 적용했다.

최종 후보에서 같은 등록 부하를 로컬 TLS PostgreSQL 세 프로세스로 재시험했다. 목적지 활성화와 경로 변경, 목적지 소유권이 기록된 `ROUTE_CONFIRMED`를 확인했다. 3,600건이 모두 접수·확정됐고 목적지의 금액과 영수증이 일치했다. 쓰기 정지 상한은 1,635ms였고 기능 시험 21개가 통과했다. 최초 전송 3,595건이 62.5ms 기준을 충족했다. 초과한 다섯 건은 새 TCP 연결이 관측되지 않았고, 서명과 원문 해시를 검산한 부하 판정은 `FAIL`이다. 최장 전송 지연은 133.788ms였고 그 주문의 타이머 콜백 대기는 52.162ms였다. 시험 DB를 모두 회수했다.

개인 AWS EC2→GCP Compute Engine의 사설 TLS 연결에서 주문 3,600건을 62.5ms 간격으로 예약했다. 두 실행 모두 쓰기 정지 상한은 5,000ms다. 제어 DB의 쓰기 정지 시작을 기준으로 단계별 확인 시각을 비교했다.

| 단계 | 직전 `163f33ff` | 재시험 `fa3a5c3f` |
| --- | ---: | ---: |
| 접수 정지 확인 | 604ms | 670ms |
| 출발지 펜싱 확인 | 1,444ms | 1,578ms |
| 최종 복제 반영 확인 | 5,810ms | 5,844ms |
| 별도 최종 데이터 확인 | 6,497ms | 6,551ms |
| 보류 기록 | 8,877ms | 8,979ms |

작업자 내부의 복제 등록 확인은 419.450ms에서 287.623ms로, 복제 해제는 671.654ms에서 571.203ms로 줄었다. 별도 최종 데이터 확인은 직전 실행보다 54ms 길었다. 각 버전을 한 번씩 측정했으며 이 자료로 전체 전환 속도의 개선을 확인할 수 없다. 별도 최종 확인에서 보류가 원장에 기록되기까지도 2,428ms가 걸렸다. 다음 실측에서는 작업자 내부 시간과 별도로 원장 쓰기·승인 근거 조회·집행 대기를 계측한다.

재시험은 목적지 활성화 전에 `SAFE_HOLD`로 멈췄다. 실행 원장의 해시 체인에서 출발지 소유권 유지와 목적지 활성화 불가를 확인했다. 시험 21개 중 20개가 통과했다. 전체 주문 대조와 완료 서명은 생성되지 않았다. 시험 종료 후 독립 조회로 AWS·GCP 전용 자원이 모두 0개이고, AWS 임시 역할과 로컬 접속 키도 회수됐음을 확인했다. [실측·원장·정리 증거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 5초 제한 중 제어 경로의 실측

`66acbafb`는 선택적으로 실행 원장의 명령 예약·선점·확정, 권한 재확인, 어댑터 실행과 읽기, 별도 증거의 측정·게시, 권한 상태 반영 시간을 기록한다. 이 기록은 판정 입력이나 실행 권한으로 소비하지 않는다. 실제 TLS PostgreSQL에서 진단 수신기가 오류를 반환해도 기존 승인·집행·확정 순서와 결과가 유지되는 것을 확인했다. 예산·전환 시험 6개, TLS 복제 시험 1개, 효과 실행·실패 시험 19개가 통과했다.

같은 개인 AWS EC2→GCP Compute Engine 구성에서 주문 3,600건을 62.5ms 간격으로 예약했다. 제어 DB는 쓰기 정지 시작부터 펜싱 확인까지 1,010ms, 최종 복제 반영 확인까지 5,129ms, 최종 데이터 확인까지 5,860ms, 보류 기록까지 8,272ms를 기록했다. 이번 변경은 계측이며, 이전 6,551ms와의 시간 차이로 속도 개선을 판단할 수 없다.

| 작업자 단조 시계 구간 | 경과 |
| --- | ---: |
| 어댑터 실행·읽기 | 4,572.974ms |
| 별도 증거 측정·게시 | 3,438.107ms |
| 권한 확인 | 121.051ms |
| 효과 원장 예약·선점·확정 | 75.089ms |
| 권한 상태 반영·리스·예산 검사 | 65.399ms |
| 개별 구간에 잡히지 않은 시간 | 5.610ms |

분해 범위는 접수 정지 효과 선점 시작부터 활성화 예산 검사 종료까지이며, 상위 작업 구간은 합산하지 않았다. 최종 데이터 효과 확정 뒤 예산 검사 종료까지 2,411.606ms가 걸렸고, 이 중 2,378.989ms는 최종 데이터에 대한 별도 증거의 측정·게시였다. 독립 접수 영수증 조회 단계에는 도달하지 않았다. 5초를 초과해 출발지 소유권을 유지한 채 목적지 활성화 전에 `SAFE_HOLD`로 멈췄고 전체 주문 대조 및 완료 서명은 생성되지 않았다.

같은 버전의 로컬 TLS 시험에서는 목적지 경로 전환과 주문 3,600건 전부의 금액·영수증 일치를 확인했다. 쓰기 정지 상한은 1,228ms였다. 최초 전송은 3,567건이 62.5ms 기준을 충족했고, 33건이 초과해 서명 판정은 `FAIL`이었다. 로컬에서는 독립 영수증 캡처 211.970ms, 전환 전 증거 게시 86.090ms, 차단 중 주문 대기 52.005ms를 각각 관측했다.

같은 날 `1a3b12e2`에서는 최종 데이터 관측자가 PostgreSQL 피어마다 새 읽기 전용 트랜잭션 하나를 열고 등록된 테이블의 지문을 함께 읽도록 변경했다. 각 테이블의 개별 증거와 서명은 유지한다. 세 테이블에 각각 1,000행을 넣은 로컬 mTLS PostgreSQL 비교 다섯 번에서 피어당 연결은 3개에서 1개, libpq의 Query·Sync 전송 경계는 15개에서 6개로 줄었다. 전후 개별 증거의 지문이 일치했고 한 테이블의 행을 바꾸면 그 테이블만 불일치로 판정했다. 개선 코드의 핵심 시험 335개, 전환 예산·작업자 시험 6개, VM·효과 실행 호환 시험 36개가 통과했고 핵심 시험 11개를 건너뛰었다. 위 AWS→GCP 수치는 개선 코드가 포함되기 전 실행의 기준값이다.

로컬 전용 DB와 이번 AWS·GCP 시험 자원을 회수했다. 클라우드의 독립 조회에서 이번 자원 0개, AWS 임시 역할과 로컬 접속 키 제거를 확인했다. [계측·서명·후속 변경·정리 기록](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · AWS→GCP 최종 증거 묶음 재시험과 후속 검증

`b1bfd926`에서 개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 연결했다. 주문 3,600건을 62.5ms 간격으로 예약했고 쓰기 접수 정지 상한은 5,000ms로 유지했다.

| 작업자 단조 시계 구간 | 기준 | 묶음 대조 재시험 |
| --- | ---: | ---: |
| 최종 데이터 별도 증거 측정·게시 | 2,378.989ms | 810.637ms |
| 쓰기 정지 효과 선점부터 활성화 예산 검사 종료 | 8,278.229ms | 6,713.494ms |

각 버전의 실환경 실행 1회에서 관측한 값이다.
재시험에서 어댑터 실행·읽기에 4,576.507ms, 별도 증거 전체의 측정·게시에는 1,909.191ms가 걸렸다.

제어 DB는 쓰기 정지 시작부터 보류 기록까지 6,709ms를 기록했다. 최종 데이터 대조는 5,873ms에 확인했다.
5초 한도를 초과해 `cutover_budget_expired_before_activation`을 기록하고 목적지 활성화 전에 `SAFE_HOLD`로 멈췄다. 원장 해시 체인에서 출발지 소유권 유지와 목적지 활성화 불가를 확인했다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.

실환경 기능 시험 21개 중 20개가 통과했다. 전용 클라우드 자원은 독립 조회에서 양쪽 모두 0개였으며 AWS 임시 역할과 로컬 접속 키를 회수했다.

`2ec7981a`에서는 쓰기 차단 관측 시 DB 도달 여부와 실제 권한·세션 확인을 한 관리자 조회로 처리했다. 각 쓰기 계정의 실제 접속 시도는 유지했다. 로컬 mTLS PostgreSQL에서 각 버전을 다섯 번 비교해 증거 해시가 같음을 검산했다. 관리자 연결은 3회에서 1회, libpq Query·Sync는 9개에서 3개로 줄었다. 연결된 쓰기 세션이 도중에 끊기면 성공으로 판단하지 않는다. 핵심 시험 336개와 전환 예산 시험 6개가 통과했다. 핵심 시험 11개는 건너뛰었다.

`6579dbc1`에서는 한 스냅샷에서 나온 테이블별 증거를 각각 서명하고 한 트랜잭션으로 게시한다. 실제 로컬 TLS PostgreSQL에서는 두 번째 증거 저장 중 실패를 주입해 첫 번째 증거, 서명, 원문까지 함께 롤백됨을 확인했다. 이어 정상 실행에서 세 증거의 서명과 판정을 개별 조회했다. 서명 증거 시험 4개, 전환 예산 시험 6개, 단위 시험 2,632개가 통과했다. 합친 소스의 PostgreSQL 핵심 시험 336개도 통과했다. 핵심 시험 11개와 단위 시험 2개는 건너뛰었다. 두 후속 변경의 실제 AWS→GCP 적용 결과는 아직 확인하지 않았다. [실측·원장·독립 정리와 후속 시험](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 쓰기 차단 확인과 원자적 증거 게시의 AWS→GCP 재시험

`925afe14`에서 개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 연결했다. 이전과 같은 등록 프로필로 발행기 4개가 주문 3,600건을 62.5ms 간격으로 예약했다. 쓰기 접수 정지 한도는 5,000ms, 클라이언트 완료 한도는 15,000ms다.

| 작업자 단조 시계 구간 | 이전 | 이번 |
| --- | ---: | ---: |
| 출발지 쓰기 차단 별도 증거 | 1,098.554ms | 778.308ms |
| 최종 데이터 별도 증거 | 810.637ms | 857.100ms |
| 별도 증거 측정·게시 합계 | 1,909.191ms | 1,635.408ms |
| 어댑터 실행과 관측 | 4,576.507ms | 5,028.246ms |
| 접수 정지 효과 선점부터 활성화 예산 확인 종료까지 | 6,713.494ms | 6,879.261ms |

각 버전의 실환경 실행 1회에서 관측한 값이다.
이번 실행은 복제 자원 회수 뒤 재확인에 972.016ms를 사용했다.

제어 DB는 쓰기 정지 시작부터 보류 기록까지 6,874ms를 기록했다. 사유는 `cutover_budget_expired_before_activation`이다. 해시 체인을 확인한 실행 원장의 마지막 상태는 `SAFE_HOLD`였다. 출발지가 소유권을 유지했고 목적지 쓰기는 열리지 않았다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.
실환경 기능 시험 21개 중 20개가 통과했다. 이번에 만든 AWS·GCP 자원은 독립 조회에서 모두 0개였으며 AWS 임시 역할과 로컬 접속 키도 회수했다.

`0e36505e`은 PostgreSQL의 디스크 크기 확인과 서버 지문 집계를 한 질의로 결합했다. 디스크 크기를 넘으면 서버에서 행 집계를 건너뛰고 기존 정렬 스트리밍으로 계산한다. 압축된 테이블의 디스크 크기가 작아도 실제 행 바이트가 한도를 넘으면 같은 방식으로 처리한다. 실제 PostgreSQL 17의 실행 계획과 서버·스트리밍 지문 일치로 확인했다. [조건식](https://www.postgresql.org/docs/17/functions-conditional.html#FUNCTIONS-CASE) · [실행 계획 검사](https://www.postgresql.org/docs/17/sql-explain.html)

로컬 mTLS PostgreSQL 두 대에서 세 테이블의 행 1,000개씩을 대조했다. 기준과 개선본의 결과 지문이 일치했고 피어당 libpq Query·Sync는 9개에서 8개로 줄었다. 첫 비교의 지연 없는 연결 중앙값은 69.600ms와 118.814ms였다. 순서를 바꾼 10회씩의 교차 비교에서는 지연 없는 로컬 중계의 중앙값이 47.147ms에서 34.668ms, DB 응답에 30ms 지연을 준 중계에서 863.070ms에서 802.395ms였다.

최종 지문 변경의 로컬 PostgreSQL 시험에서 핵심 337개, 복제 1개, 전환 예산 6개가 통과했다. 핵심 11개는 건너뛰었다. 이 변경을 포함한 클라우드 전환은 아직 재시험하지 않았다. [원장·실측·검증·정리 근거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 지문 크기 검사 통합 이후 AWS→GCP 재시험

`615406f7`에서 개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 검증했다. 네 발행기가 이전과 같은 등록 계약으로 주문 3,600건을 62.5ms 간격에 예약했다. 쓰기 접수 정지 5,000ms와 클라이언트 완료 15,000ms 기준을 적용했다.

| 작업자 단조 시계 구간 | 이전 | 이번 |
| --- | ---: | ---: |
| 복제 회수 전 대조 | 668.924ms | 629.758ms |
| 복제 회수 후 재확인 | 972.016ms | 712.248ms |
| 별도 최종 데이터 확인 | 693.732ms | 636.708ms |
| 최종 데이터 별도 증거 관측·게시 | 857.100ms | 810.364ms |
| 어댑터 실행·확인 전체 | 5,028.246ms | 4,775.467ms |
| 접수 정지 효과 선점부터 활성화 예산 검사 종료까지 | 6,879.261ms | 6,912.300ms |

각 버전의 실환경 실행 1회에서 관측한 값이다.
이번 실행의 로컬 제어 호스트에서 별도 PostgreSQL 회귀 시험이 함께 실행됐다. 제어 경로의 시간 차이는 코드 변경 효과로 확정할 수 없다.

제어 DB 기준 쓰기 정지 시작부터 보류 기록까지 6,903ms가 걸렸다. `cutover_budget_expired_before_activation`로 `SAFE_HOLD`에 들어갔다. 해시 체인을 확인한 원장에서 출발지가 소유권을 유지했고 목적지 쓰기가 열리지 않았음을 확인했다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.
실환경 기능 시험 21개 중 20개가 통과했다. 별도 조회에서 이번 AWS·GCP 자원이 모두 0개였으며 임시 AWS 역할과 로컬 접속 키를 회수했다.

`c1a1b37b`은 읽기 전용 반복 조회 스냅샷과 지문용 시간대·출력 형식을 한 요청으로 설정한다. 기존 트랜잭션에서 새 스냅샷을 요청하면 거부한다. 실제 PostgreSQL은 동시에 커밋한 쓰기를 기존 스냅샷에 보이지 않게 했고 쓰기 요청을 거부했다. 종료 후 원래 세션 형식이 복원됐고 두 피어는 별도 연결에서 동시에 읽었다. [PostgreSQL 트랜잭션 특성](https://www.postgresql.org/docs/17/sql-set-transaction.html) · [트랜잭션에만 적용하는 설정](https://www.postgresql.org/docs/17/sql-set.html)

두 로컬 mTLS PostgreSQL에서 테이블 3개에 각각 1,000행을 넣어 교차 비교했다. 개별 테이블과 시퀀스 대조 결과의 지문이 같았고 피어당 Query·Sync는 8개에서 7개였다. 각 버전 10회 기준 지연 없는 중계에서는 중앙값 30.170ms와 27.103ms, DB 응답에 30ms 지연을 둔 중계에서는 792.700ms와 732.909ms를 기록했다.

최종 버전의 PostgreSQL 핵심 시험 338개, 복제 1개, 전환 예산 6개가 통과했다. 핵심 시험 11개는 건너뛰었다. 이번 클라우드 실행의 소스에는 스냅샷 설정 변경이 포함되지 않았다. [실측·회귀·실행 원장·회수 근거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 읽기 전용 스냅샷 설정 통합의 AWS→GCP 재시험

`fd32d887`에서 개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 검증했다. 네 발행기가 같은 계약으로 주문 3,600건을 62.5ms 간격에 예약했다. 쓰기 접수 정지 한도는 5,000ms다.
같은 Mac의 이번 PostgreSQL 회귀 시험은 클라우드 부하가 시작되기 전에 종료됐다.

| 작업자 단조 시계 구간 | 이전 | 이번 |
| --- | ---: | ---: |
| 복제 회수 전 대조 | 629.758ms | 519.934ms |
| 복제 회수 후 재확인 | 712.248ms | 609.395ms |
| 별도 최종 데이터 확인 | 636.708ms | 518.498ms |
| 최종 데이터 별도 증거 관측·게시 | 810.364ms | 680.501ms |
| 어댑터 실행·확인 전체 | 4,775.467ms | 4,157.655ms |
| 접수 정지 효과 선점부터 활성화 예산 검사 종료까지 | 6,912.300ms | 5,899.741ms |

각 버전의 실환경 실행 1회에서 관측한 값이다. 이전 실행은 같은 호스트의 회귀 시험과 64.5초 겹쳤으므로 시간 차이를 코드 효과로 확정하지 않는다.

제어 DB에서 쓰기 정지 시작 후 최종 변경 적용은 4,622ms, 별도 최종 상태 확인은 5,188ms에 확정됐다.
제어 DB는 쓰기 정지 시작부터 보류 기록까지 5,895ms를 기록했다. `cutover_budget_expired_before_activation`로 `SAFE_HOLD`에 들어갔다. 원장 해시 체인에서 출발지 소유권 유지와 목적지 쓰기 차단을 확인했다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.
실환경 기능 시험 21개 중 20개가 통과했다. 전용 AWS·GCP 자원은 독립 조회에서 모두 0개였으며 임시 AWS 역할과 로컬 접속 키도 회수됐다.

`ada85c82`은 같은 읽기 전용 스냅샷의 시퀀스 정의 조회를 첫 테이블 지문 배치에 묶었다. 로컬 PostgreSQL 시험에서는 17개 테이블을 두 배치로 읽으면서 메타데이터 조회가 한 번만 실행되는지 확인했다. 서버 집계와 바이너리 스트리밍 경로에서 각각 같은 지문을 얻었다. [Psycopg 파이프라인](https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html)

로컬 mTLS PostgreSQL 두 대의 테이블 3개에 각각 1,000행을 넣고 버전당 10회 교차 비교했다. 테이블과 시퀀스 결과의 지문은 같았고 피어당 Query·Sync는 7개에서 6개였다. 지연 없는 중계에서 중앙값은 76.567ms와 46.802ms, DB 응답에 30ms 지연을 둔 중계에서는 785.831ms와 709.698ms였다.

최종 버전의 로컬 PostgreSQL 핵심 시험 340개, 복제 1개, 전환 예산 6개가 통과했다. 핵심 시험 11개는 건너뛰었다. 시퀀스 조회를 묶은 변경은 클라우드 재시험이 남았다. [실측·회귀·실행 원장·회수 근거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 시퀀스 조회 통합의 AWS→GCP 재시험

`471f6fb3`에서 개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 재시험했다. 발행기 4개가 이전과 같은 계약으로 주문 3,600건을 62.5ms 간격에 예약했다. 쓰기 접수 정지 한도는 5,000ms다.
같은 Mac의 이번 PostgreSQL 회귀 시험과 클라우드 부하는 시험 로그 기준으로 겹치지 않았다.

| 작업자 단조 시계 구간 | 이전 | 이번 |
| --- | ---: | ---: |
| 복제 회수 전 대조 | 519.934ms | 478.021ms |
| 복제 회수 후 재확인 | 609.395ms | 547.996ms |
| 별도 최종 데이터 확인 | 518.498ms | 435.077ms |
| 최종 데이터 별도 증거 관측·게시 | 680.501ms | 648.286ms |
| 어댑터 실행·확인 전체 | 4,157.655ms | 4,012.298ms |
| 접수 정지 효과 선점부터 활성화 예산 검사 종료까지 | 5,899.741ms | 5,696.712ms |

버전별 실환경 실행 1회의 관측이며, 시간 차이에서 코드 변경의 효과를 분리할 수 없다.

제어 DB에서 쓰기 정지 시작 후 최종 변경 적용은 4,525ms, 별도 최종 상태 확인은 5,017ms에 확정됐다.
제어 DB는 쓰기 정지 시작부터 보류 기록까지 5,692ms를 기록했다. `cutover_budget_expired_before_activation`가 기록됐고 원장 상태는 `SAFE_HOLD`였다. 분류는 `CONTRACT_BREACH`다. 원장 해시 체인에서 출발지 소유권과 쓰기 차단이 유지됐고 목적지 쓰기가 열리지 않았음을 확인했다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.
실환경 기능 시험 21개 중 20개가 통과했다. 독립 조회로 이번 실행에서 생성한 AWS·GCP 자원이 모두 0개임을 확인했다. 임시 AWS 역할과 로컬 접속 키도 회수했다.

### 12월 18일 · 최종 지문과 주문 영수증을 같은 읽기 스냅샷에서 비교

`99aade14`부터 목적지의 데이터 지문과 `ORDER-01`의 주문·영수증 대조를 같은 읽기 전용 스냅샷에서 수행한다. 출발지 지문은 별도 연결에서 읽으며 두 판정은 각각 서명한다. 실제 PostgreSQL에서 양쪽 데이터 지문이 일치하고 양쪽에 같은 주문 영수증이 누락된 경우, 데이터 지문 판정은 통과하고 주문 판정은 실패해 목적지 활성화가 차단됐다.

로컬 mTLS PostgreSQL 두 대에 테이블 3개를 두고 각각 1,000행으로 버전당 10회 교차 비교했다. 두 판정 결과의 지문은 같았다. 목적지 연결 대여는 2회에서 1회, Query·Sync는 7개에서 4개로 줄었다. 출발지 Query·Sync는 4개였다. 지연 없는 로컬 중계 중앙값은 20.296ms와 12.303ms였다. DB 응답에 30ms 지연을 둔 중계에서는 497.482ms와 266.601ms였다.

최종 버전의 로컬 PostgreSQL 핵심 시험 341개, 복제 1개, 전환 예산 7개가 통과했다. 핵심 시험 11개는 건너뛰었다. 이번 AWS→GCP 실행에는 주문 대조 통합이 포함되지 않았다. [실측·원장·회귀·회수 근거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 주문 영수증 대조 통합의 AWS→GCP 재시험

`cc7425b1`에서 개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 재시험했다. 발행기 4개가 이전과 같은 계약으로 주문 3,600건을 62.5ms 간격에 예약했다. 쓰기 접수 정지 한도는 5,000ms다.
같은 Mac의 PostgreSQL 회귀·교차 시험은 파일 기록 기준으로 클라우드 부하와 겹치지 않았다.

| 작업자 단조 시계 구간 | 이전 | 이번 |
| --- | ---: | ---: |
| 복제 회수 전 대조 | 478.021ms | 457.206ms |
| 복제 회수 후 재확인 | 547.996ms | 515.857ms |
| 별도 최종 데이터 확인 | 435.077ms | 446.136ms |
| 최종 데이터 별도 증거 관측·게시 | 648.286ms | 402.341ms |
| 어댑터 실행·확인 전체 | 4,012.298ms | 3,909.878ms |
| 접수 정지 효과 선점부터 활성화 예산 검사 종료까지 | 5,696.712ms | 5,346.608ms |

버전별 실환경 실행 1회의 관측이며, 시간 차이에서 코드 변경의 효과를 분리할 수 없다.

제어 DB에서 쓰기 정지 시작 후 최종 변경 적용은 4,417ms, 별도 최종 상태 확인은 4,909ms에 확정됐다.
제어 DB는 쓰기 정지 시작부터 보류 기록까지 5,341ms를 기록했다. `cutover_budget_expired_before_activation`가 기록됐고 원장 상태는 `SAFE_HOLD`였다. 분류는 `CONTRACT_BREACH`다. 원장 해시 체인에서 출발지 소유권과 쓰기 차단이 유지됐고 목적지 쓰기가 열리지 않았음을 확인했다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.
실환경 기능 시험 21개 중 20개가 통과했다. 독립 조회로 이번 실행에서 생성한 AWS·GCP 자원이 모두 0개임을 확인했다. 임시 AWS 역할과 로컬 접속 키도 회수했다.

첫 AWS 정리는 EC2 볼륨 목록 조회와 삭제 사이에 볼륨이 사라져 `InvalidVolume.NotFound`에서 중단됐다. 같은 실행 영수증으로 정리만 다시 요청했다. 위 시험 수는 처음 실행의 pytest XML에서 읽었고, 첫 종료 오류도 별도로 기록했다. `5bd27bce`부터 이 오류는 소유 범위의 자원 목록을 재조회한다. 이미 사라진 볼륨과 삭제 권한 오류를 각각 확인했으며 관련 시험 38개가 통과했다. [EC2 API의 조회 일관성](https://docs.aws.amazon.com/ec2/latest/devguide/eventual-consistency.html)

### 12월 18일 · 시퀀스 상태와 최종 복제 카탈로그 대조

`49d01b38`부터 현재 시퀀스 위치를 최대 16개씩 읽고, 마지막 배치에서 복제 카탈로그를 읽는다. 등록 테이블 지문을 먼저 읽고 시퀀스 상태 뒤에 슬롯·발행·구독을 관측한다. 복제 등록의 범위 검사와 이후의 독립 최종 상태 확인을 유지했다. [PostgreSQL 격리와 시퀀스 상태](https://www.postgresql.org/docs/17/transaction-iso.html) · [Psycopg 파이프라인](https://www.psycopg.org/psycopg3/docs/advanced/pipeline.html)

| 피어당 시퀀스 | 피어당 Query·Sync | 지연 없는 로컬 중계 | DB 응답 30ms 지연 중계 |
| ---: | --- | ---: | ---: |
| 1 | 출발지 6→5 · 목적지 6→5 | 21.410→25.297ms | 339.142→318.628ms |
| 18 | 출발지 23→6 · 목적지 23→6 | 22.009→18.865ms | 880.168→334.998ms |

전용 로컬 mTLS PostgreSQL 두 대에 테이블 3개와 테이블당 1,000행을 넣었다. 각 조건·버전 10회 교차 비교에서 최종 행 수, 지문 일치, 시퀀스 동등성, 복제 자원 부재 판정이 일치했다.
로컬 PostgreSQL 핵심 시험 342개, 복제 1개, 전환 예산 7개가 통과했다. 핵심 시험 11개는 건너뛰었다. 호출 여부가 섞인 17개 추가 시퀀스와 따옴표가 필요한 식별자를 복원했고, 마지막 시퀀스를 바꾸자 재검증이 보류됐다. 구독 연결 정보나 범위가 바뀐 경우에도 최종 복제 확인을 통과시키지 않았다. 이번 AWS→GCP 실행에는 이 시퀀스 배치 변경이 포함되지 않았다. [실측·원장·회귀·회수 근거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 시퀀스·복제 카탈로그 통합의 AWS→GCP 재시험

`18ac7053`에서 개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 재시험했다. 발행기 4개가 이전과 같은 계약으로 주문 3,600건을 62.5ms 간격에 예약했다. 쓰기 접수 정지 한도는 5,000ms다.
같은 Mac의 PostgreSQL 회귀·교차 시험은 파일 기록 기준으로 클라우드 부하와 겹치지 않았다.

| 작업자 단조 시계 구간 | 이전 | 이번 |
| --- | ---: | ---: |
| 복제 회수 전 대조 | 457.206ms | 455.922ms |
| 복제 회수 후 재확인 | 515.857ms | 436.035ms |
| 별도 최종 데이터 확인 | 446.136ms | 435.869ms |
| 출발지 쓰기 차단 별도 증거 관측·게시 | 818.630ms | 786.880ms |
| 최종 데이터 별도 증거 관측·게시 | 402.341ms | 369.545ms |
| 어댑터 실행·확인 전체 | 3,909.878ms | 3,743.325ms |
| 접수 정지 효과 선점부터 활성화 예산 검사 종료까지 | 5,346.608ms | 5,111.592ms |

버전별 실환경 실행 1회의 관측이며, 시간 차이에서 코드 변경의 효과를 분리할 수 없다.

제어 DB에서 쓰기 정지 시작 후 최종 변경 적용은 4,226ms, 별도 최종 상태 확인은 4,710ms에 확정됐다.
제어 DB는 쓰기 정지 시작부터 보류 기록까지 5,107ms를 기록했다. `cutover_budget_expired_before_activation`가 기록됐고 원장 상태는 `SAFE_HOLD`였다. 분류는 `CONTRACT_BREACH`다. 원장 해시 체인에서 출발지 소유권과 쓰기 차단이 유지됐고 목적지 쓰기가 열리지 않았음을 확인했다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.
실환경 기능 시험 21개 중 20개가 통과했다. 독립 조회로 이번 실행에서 생성한 AWS·GCP 자원이 모두 0개임을 확인했다. 임시 AWS 역할과 로컬 접속 키도 회수했다. 이번에는 실행기의 AWS·GCP 자동 정리가 모두 정상 종료됐다.

### 12월 18일 · 등록된 쓰기 계정의 독립 관측

`a8224995`부터 관리자 권한 조회는 등록된 `public` 테이블을 확인한다. 전용 PostgreSQL에서 다른 스키마에 같은 이름의 테이블을 만들고, 등록 테이블에 컬럼 쓰기 권한을 남겼다. 이전 구현의 차단 관측은 통과했지만 변경 후에는 등록된 쓰기 권한을 확인해 판정을 차단했다. [PostgreSQL 스키마 검색 경로](https://www.postgresql.org/docs/17/ddl-schemas.html#DDL-SCHEMAS-PATH)

`dc3356f4`부터 계정 접속은 최대 네 개가 동시에 진행된다. 실제 쓰기 요청과 롤백은 한 번에 하나씩 수행하고, 모든 접속 종료 후 관리자 세션에서 권한과 열린 세션을 확인한다. 실제 두 역할의 쓰기가 가능한 경우에도 시험 행이 남지 않았고 게이트 검증은 실패했다.

전용 mTLS PostgreSQL에서 앱·배치 두 역할의 실제 접근 거부를 조건·버전마다 10회 교차 측정했다. 두 역할의 거부와 관리자 권한 확인 결과가 같은 지문을 냈다. 지연 없는 로컬 중계에서는 16.893ms와 13.030ms, DB 응답에 30ms 지연을 준 중계에서는 495.928ms와 363.362ms를 기록했다.

로컬 PostgreSQL 핵심 시험 344개, 복제 1개, 전환 예산 7개가 통과했다. 핵심 시험 11개는 건너뛰었다. 이번 AWS→GCP 실행에는 계정 접속 관측 변경이 포함되지 않았다. [실측·원장·회귀·회수 근거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)

### 12월 18일 · 동시 쓰기 계정 확인의 AWS→GCP 재시험

`dd6ac4c4`에서 개인 AWS EC2와 GCP Compute Engine의 사설 TLS PostgreSQL을 재시험했다. 발행기 4개가 이전과 같은 계약으로 주문 3,600건을 62.5ms 간격에 예약했다. 쓰기 접수 정지 한도는 5,000ms다.
같은 Mac의 PostgreSQL 회귀·교차 시험은 파일 기록 기준으로 클라우드 부하와 겹치지 않았다.

| 작업자 단조 시계 구간 | 이전 | 이번 |
| --- | ---: | ---: |
| 복제 회수 전 대조 | 455.922ms | 434.307ms |
| 등록된 복제 자원 해제 | 574.030ms | 524.259ms |
| 복제 회수 후 재확인 | 436.035ms | 440.658ms |
| 별도 최종 데이터 확인 | 435.869ms | 435.418ms |
| 출발지 쓰기 차단 별도 증거 관측·게시 | 786.880ms | 569.874ms |
| 최종 데이터 별도 증거 관측·게시 | 369.545ms | 365.405ms |
| 어댑터 실행·확인 전체 | 3,743.325ms | 3,708.311ms |
| 접수 정지 효과 선점부터 활성화 예산 검사 종료까지 | 5,111.592ms | 5,077.949ms |

버전별 실환경 실행 1회의 관측이며, 시간 차이에서 코드 변경의 효과를 분리할 수 없다.

제어 DB에서 쓰기 정지 시작 후 최종 변경 적용은 4,030ms, 별도 최종 상태 확인은 4,670ms에 확정됐다.
제어 DB는 쓰기 정지 시작부터 보류 기록까지 5,070ms를 기록했다. `cutover_budget_expired_before_activation`가 기록됐고 원장 상태는 `SAFE_HOLD`였다. 분류는 `CONTRACT_BREACH`다. 원장 해시 체인에서 출발지 소유권과 쓰기 차단이 유지됐고 목적지 쓰기가 열리지 않았음을 확인했다. 전체 주문 대조와 서명된 완료 결과는 생성되지 않았다.
실환경 기능 시험 21개 중 20개가 통과했다.
독립 조회에서 이번 실행의 AWS·GCP 자원이 모두 0개였다. 임시 AWS 역할과 로컬 접속 키도 회수했다.

접속 엔드포인트의 네트워크 인터페이스가 남아 최초 AWS 정리가 제한 시간 안에 끝나지 않았다. 같은 실행 영수증으로 정리만 재시도했다. 최초 시행의 pytest XML과 실행 원장에서 시험 수와 보류를 따로 검증했다.
시험 태그 조회에 나타나지 않은 엔드포인트를 인터페이스의 참조로 찾았다. 계정·시험 VPC·서브넷·보안 그룹·인터페이스·생성 시간을 대조해 그 엔드포인트만 삭제 요청했다. [EC2 Instance Connect Endpoint 정리](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/delete-ec2-instance-connect-endpoint.html)

### 12월 18일 · 단일 권한 관측과 동시 복제 등록 확인

`2c0a9ce2`부터 유휴 관리자 연결에서 등록 테이블 권한과 세션 상태를 읽는 한 문장에 별도의 트랜잭션 시작·종료 왕복이 필요하지 않다. 호출자가 열어 둔 트랜잭션과 연결 설정은 유지했다. 실제 DB에서 유휴 상태와 호출자가 읽기 전용 트랜잭션을 연 경우를 각각 확인했다. [Psycopg 트랜잭션](https://www.psycopg.org/psycopg3/docs/basic/transactions.html#autocommit-transactions)

`2171eb68`부터 복제 해제 전에 출발지 발행·슬롯과 목적지 구독을 독립 연결에서 동시에 확인한다. 둘 다 등록 범위와 일치한 뒤 구독을 비활성화·분리하고 기존 순서대로 해제한다. 잘못된 출발지 발행 범위로 실제 시험했을 때 목적지 구독과 출발지 슬롯이 유지됐다.

| 실제 DB에서 측정한 구간 | 지연 없는 로컬 중계 | DB 응답 30ms 지연 중계 |
| --- | ---: | ---: |
| 두 쓰기 역할과 관리자 권한 확인 | 23.100→15.345ms | 367.405→308.236ms |
| 등록된 복제 자원 해제 | 23.162→21.282ms | 566.720→529.027ms |

전용 로컬 mTLS PostgreSQL에서 각 버전·조건을 10회 교차 측정했다. 관리자 카탈로그 Query·Sync는 3회에서 1회로 줄었다. 실제로 등록된 발행·비활성 구독·슬롯을 만든 뒤 해제하고 양쪽에서 부재를 재확인했다. 복제 해제의 쿼리 수는 같았다. 실행 중인 복제 작업자와 잘못된 등록은 별도 TLS 통합 시험에서 검증했다.
핵심 시험 346개, 실제 복제 1개, 전환 예산 7개 통과. 핵심 시험 11개는 건너뛰었다. 이번 AWS→GCP 실행에는 두 변경이 포함되지 않았다. [실측·원장·회귀·회수 근거](../evidence/aws-gcp-sustained-intake-hold-20261218.json)
