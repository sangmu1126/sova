# AWS↔GCP 직접 이전 검증

## 1. 첫 지원 프로필

AWS 서울 EC2와 GCP 서울 Compute Engine에서 동일한 주문 앱 소스와 PostgreSQL 17을 실행한다. 각 방향을 새 시험 ID와 독립 DB 두 개로 검증한다. AWS→GCP와 GCP→AWS는 모두 목적지에서 신규 주문을 만든 뒤 출발지로 복귀한다.

기존 GCE→개인 RKE2 시험에서 확인한 PostgreSQL 이전 어댑터, 업무 데이터와 시퀀스 대조, HTTPS 요청과 경로 되읽기를 재사용한다. 두 VM은 동일 소스 번들을 같은 방식으로 배포한다. 최초 시험은 전체 복사 중 쓰기를 정지하는 경로다. 운영 제어면 승인, 무중단 자격, 외부 사용자 진입점은 별도 검증으로 다룬다.

| 방향 | 이전 전 | 목적지 전환 직후 | 복귀 후 |
| --- | --- | --- | --- |
| AWS→GCP→AWS | AWS에서 주문 생성 및 중복 요청 재현 | GCP에서 기존 주문 조회, 신규 주문 생성 | AWS에서 GCP 신규 주문 조회 |
| GCP→AWS→GCP | 새 GCP DB에서 주문 생성 및 중복 요청 재현 | AWS에서 기존 주문 조회, 신규 주문 생성 | GCP에서 AWS 신규 주문 조회 |

## 2. 실행과 통과 조건

1. 계정·프로젝트를 읽기 전용으로 확인한다. 개인 환경 한 쌍을 실행 ID와 결속한다. 시험 전용 디스크, VM, 접근 경로만 사용한다. DB·앱 서비스는 루프백에서만 수신하고, SSH는 AWS EC2 Instance Connect Endpoint 및 GCP IAP를 통해 연결한다.
2. 인스턴스 신원, SSH 호스트 키, 앱 번들 해시를 결속한다. 맥의 시험용 고정 진입점에서 양쪽 앱을 DNS 이름과 CA까지 검증한다. 양쪽 PostgreSQL 시스템 ID·버전·TLS를 독립 조회한다.
3. 쓰기 요청을 멈추고 기존 쓰기 권한과 세션을 닫는다. 기존 어댑터로 주문·작업·멱등성 테이블과 시퀀스를 복사한다. 각 효과는 새 어댑터 인스턴스를 통해 되읽는다.
4. 데이터와 시퀀스 대조, 원본 쓰기 거부, 목적지 단일 쓰기, 진입점 응답을 확인한다. 목적지 신규 주문의 ID를 실제 시퀀스 다음 값과 대조한다.
5. 목적지의 신규 주문까지 복사해 복귀한다. 두 DB를 다시 대조하고 출발지 단일 쓰기와 고정 진입점에서의 주문 조회를 확인한다. 실패한 HTTP 업무 요청을 SQL 쓰기로 대체하면 직접 이전 결과를 통과로 기록할 수 없다.
6. 각 방향의 HTTP 결과·효과 측정값·쓰기 정지 관측 구간을 저장한다. 실패 시에도 생성 범위를 정리하고 각 클라우드 API에서 남은 시험 자원을 재조회한다.

## 3. 운영 프로필에 필요한 추가 검증

- **관리형 PostgreSQL** — RDS와 Cloud SQL에서 접속·복제 권한, TLS, 슬롯과 WAL 상한, 스키마·시퀀스 보정, 쓰기 중 최종 변경 추적과 역동기화를 두 방향으로 검증한다. 이 리포지토리의 관리형 DB 어댑터 통합 시험은 별도 진입점이다. [RDS 논리 복제](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/PostgreSQL.Concepts.General.FeatureSupport.LogicalReplication.html) · [Cloud SQL 논리 복제](https://docs.cloud.google.com/sql/docs/postgres/replication/configure-logical-replication) · [PostgreSQL 17 복제 제약](https://www.postgresql.org/docs/17/logical-replication-restrictions.html)
- **진입점과 전송망** — AWS↔GCP 전용 사설 경로, 고정 공개 주소, TLS 종료, 세션 재접속을 실제로 검증한다. 출발지 장애를 견디는 프로필에는 진입점과 실행 제어의 독립성 시험도 포함한다. [AWS와 Google Cloud HA VPN](https://docs.cloud.google.com/network-connectivity/docs/vpn/how-to/connect-ha-vpn-aws-peer-gateway)
- **보호와 종속성** — IAM 권한 대조, 저장소의 객체 해시·권한, KMS·Secret 대체, 감사 로그, 작업자 중복 방지와 백업 복원을 각 환경에서 독립 측정한다.
- **가용성과 비용** — 대표 부하에서 실패·유실·중복·쓰기 정지·복귀 시간을 관측하고 승인된 목표와 비교한다. 전송·이중 운영 비용과 정리 결과도 기록한다.

## 4. 구현과 검증 기록

- 개발 기준은 GCE→RKE2 작업의 `4812424`다.
- AWS↔GCP의 실행 원문에는 실제 자원 식별 정보가 들어가므로 증거 디렉터리를 Git 밖에 둔다. 문서에는 비식별 검증 요약만 남긴다.

## 5. 재현 명령

저장소 루트에서 `src`, `tests`, `infra/personal-journey`를 Python 검색 경로에 두고 실행한다. 로컬 시험에는 Docker에 캐시된 PostgreSQL 17 이미지가 필요하다. 각 방향에서 새 DB 두 개와 HTTPS 앱 두 개를 띄운 뒤 종료 및 삭제를 확인한다.

```bash
PYTHONPATH=src:tests:infra/personal-journey \
  python tests/qualification_direct_cloud_local.py /private/tmp/sova-direct-local-new
```

실환경에는 이전 개인 GCP 프로젝트의 Compute·IAP가 이미 활성화돼 있어야 한다. AWS는 STS로 지정된 개인 계정과 일치해야 한다. 기존 EC2 Instance Connect 서비스 연결 역할이 있으면 재사용한다. 역할이 없는 개인 계정은 `--allow-temporary-eice-role`을 명시해 AWS 표준 서비스 역할을 생성할 수 있다. 실행 ID 설명과 역할 ID로 소유권을 확인하고, 시험 엔드포인트를 정리한 뒤 IAM 삭제 작업 및 역할 부재를 검증한다. 다른 작업이 만든 역할은 삭제하지 않는다. VM에는 단기 종료 설정을 두고, 시험 종료 시 네트워크·디스크·접속 엔드포인트까지 API로 별도 확인한다. [AWS 서비스 연결 역할](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/eice-slr.html)

승인된 GCP 프로젝트를 `SOVA_GCP_TRIAL_PROJECT`에 설정한다. 먼저 각 방향별 새 폴더로 `--preflight-only`를 실행한다. 양쪽 신원·이미지 조건을 확인한 뒤 `preflight_passed`와 `provisioning_ready`가 모두 참이면 다른 새 폴더에서 `--preflight-only`를 뺀 명령을 실행할 수 있다. 역할이 없고 임시 역할 사용을 명시하지 않은 읽기 전용 실행은 `aws_access_mode: eice-role-absent`와 `provisioning_ready: false`를 기록한다. 개인 AWS·GCP에서 이 조건으로 두 공급자 사전 조회를 확인했다. 리소스 생성은 시작되지 않았다.

```bash
PYTHONPATH=src:tests:infra/personal-journey \
  python infra/personal-journey/qualify_aws_gcp.py \
  --aws-profile default --direction aws-to-gcp \
  --artifacts /private/tmp/sova-aws-to-gcp-preflight-new --preflight-only
```

반대 방향은 `--direction gcp-to-aws`와 새 출력 폴더를 사용한다. 성공과 실패 모두 `result.json`을 기록한다. `passed`는 업무 검증이며 `cleanup_verified`는 양쪽 클라우드 인벤토리의 정리 결과다. 후속 정리는 해당 방향의 동일한 실행 폴더와 `--cleanup-only`로 실행한다. 쓰기 정지 관측값에는 쓰기 중지 효과 시작부터 경로 검증 완료까지의 시간이 포함된다. 대표 부하의 사용자 요청 지연이나 실패율은 별도로 측정한다.

`--online-cdc`를 사용하면 양쪽 VM의 검증된 SSH 터널과 각 서버의 루프백 경로에만 TLS PostgreSQL 복제를 연다. 쓰기를 닫기 전에 출발지에서 새 주문을 쓰고 목적지에서 읽는다. 목적지의 쓰기 제한과 출발지의 등록된 TLS 복제 신원을 같이 검사한다. 복귀도 같은 방식으로 확인하고 발행·구독·슬롯을 정리한다.

임시 쓰기 정지 중의 접수까지 시험하려면 `--online-cdc`와 `--intake-postgres-bin`, `--intake-postgres-sha256`, `--intake-initdb-sha256`을 함께 지정한다. 고정한 로컬 PostgreSQL 바이너리로 두 업무 DB와 별도인 접수 저장소를 기동한다. HTTPS 접수 역할과 처리 역할을 나눈다. 기존 쓰기 연결을 닫은 뒤 같은 주소에서 주문을 `202`로 접수하고, 재요청에서 같은 접수 ID를 받으며, 처리기가 주문을 대기 상태로 남기는지 확인한다. 경로를 바꾼 뒤 저장된 접수를 처리하고 새 접수 서버에서 영수증을 다시 읽는다. 활성 클라우드 DB의 주문 ID·금액과 일치해야 한다. 이전 중 받은 주문은 복귀 뒤에도 확인한다.

이 시험에서 방향별로 한 건씩 전환 중 접수한다. 지속 부하와 실제 고객 진입점의 가용성은 별도 증거가 필요하다. `durable_intake`에는 접수 응답 시간과 확정 시점, 독립 DB 대조를 남긴다. `durable_intake_local_control`에는 접수용 DB 종료와 시험 파일 회수를 기록한다.

## 6. 검증 결과 · 2026-12-04

| 검증 | 효과 되읽기 | 실제 업무 HTTPS | 전환 / 복귀 쓰기 정지 관측 구간 |
| --- | ---: | ---: | --- |
| AWS→GCP 방향 하네스의 로컬 실행 | 15/15 | 5/5 | 2.584초 / 2.252초 |
| GCP→AWS 방향 하네스의 로컬 실행 | 15/15 | 5/5 | 2.525초 / 2.423초 |

각 방향에서 독립 PostgreSQL 17 두 대를 실행했고, TLS 검증, 데이터·시퀀스 대조, 단일 쓰기, 목적지 신규 주문의 출발지 재조회가 모두 통과했다. 첫 실행은 Docker 자동 삭제 응답보다 빠르게 조회해서 정리 단계가 실패했다. 삭제 상태 재조회를 반영해 두 방향을 새로 실행했고, 마지막 Docker 인벤토리에서 이번 시험 컨테이너 0개를 확인했다.

GCP 개인 프로젝트 활성 상태, Compute·IAP 활성화, 고정 Debian 이미지 READY와 x86_64는 실제 API에서 확인했다. 로컬 검증 시점에는 AWS 신원 조회가 승인 검토에서 보류됐다. 이 단계에서 과금 리소스 생성은 없었다. 이후 개인 클라우드 시험 결과는 7절에 기록했다.

## 7. 개인 클라우드에서의 직접 시험 · 2026-12-04 KST

당사자 요청에 따라 이전 팀 작업의 AWS 프로필 대신 개인 프로필을 사용했다. STS 계정과 등록된 개인 GCP 프로젝트를 대조했다. AWS 서울과 GCP 서울에 실행 전용 Debian x86_64 VM을 두고 PostgreSQL 17 및 동일 주문 앱 번들의 HTTPS 응답을 검증했다. 앱과 PostgreSQL은 각 VM의 루프백에 바인딩했다. Mac의 고정 시험 주소가 AWS와 GCP의 인증된 터널을 사용해 요청을 전달했다.

먼저 AWS에서 주문을 생성하고 GCP 전환 뒤 새 주문을 생성했다. AWS로 복귀한 뒤 그 주문을 같은 진입점에서 조회했다. 모든 효과의 독립 되읽기, 업무 요청, 양쪽 데이터·시퀀스 일치와 단일 쓰기를 확인했다.

첫 실행의 AWS 정리 확인 중 IAM API가 `NoSuchEntity`를 반환했다. 별도 조회에서 IAM 역할과 AWS 시험 VPC·디스크의 부재를 확인했고, 같은 실행 ID로 재조정해 AWS·GCP 정리 완료를 기록했다. 새 구현은 삭제 작업 조회가 일시적으로 실패하면 실제 역할 부재를 확인하고, 역할이 남아 있으면 정해진 시간 동안 다시 조회한다.

| 독립 실행 | 효과 되읽기 | 실제 업무 HTTPS | 전환 / 복귀 쓰기 정지 관측 구간 |
| --- | ---: | ---: | --- |
| AWS→GCP→AWS | 15/15 | 5/5 | 9.220초 / 13.576초 |
| GCP→AWS→GCP | 15/15 | 5/5 | 13.322초 / 10.018초 |

두 실행은 각각 새 시험 VM과 별도 PostgreSQL 17.12 데이터베이스를 사용했다. 양쪽에서 목적지에 쓴 주문의 복귀 후 보존을 확인했다. 측정 시간에는 쓰기 중지 효과 시작부터 경로 되읽기까지가 포함된다. 공개 진입점, 지속 쓰기 부하, 관리형 DB 및 무중단 운영 자격은 별도 검증 범위다.

09:01:50 KST 별도 인벤토리 재조회에서 두 실행 ID 모두 AWS 인스턴스·EBS·접속 엔드포인트·게이트웨이·서브넷·보안 그룹·VPC 0개, GCP VM·디스크·방화벽·서브넷·네트워크 0개를 확인했다. 임시 AWS IAM 서비스 역할도 남아 있지 않았다.

## 12월 15일 PostgreSQL 쓰기 권한 검사 반영 후 재실행

`8da1d4f`로 개인 서울 EC2에서 Compute Engine으로 주문 앱과 PostgreSQL을 전환한 뒤 EC2로 복귀했다. 실행 단계 15개에서 실제 시스템 상태를 읽어 확인했고 HTTPS 업무 검사 5개가 통과했다. 양방향의 데이터·시퀀스 지문이 일치했고, GCP에서 새로 받은 주문을 복귀한 AWS 앱에서 읽었다. 두 환경의 단일 업무 쓰기 주체와 인증 없는 요청의 거부를 확인했다.

쓰기 차단 시작부터 경로 확인까지 이전 9.710초, 복귀 12.361초였다. 시험 수집기가 실제 HTTPS 요청 29회를 관측해 미확정 결과 0건을 기록했다. 이 구간과 표본은 해당 전용 시험의 관측치다. 전용 AWS·GCP 자원을 회수하고 부재를 재조회했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/cloud-direct-writer-guard.4gHV45/trial`에 있다. 실행 보고서와 관측 보고서 SHA-256은 각각 `764cad6e6513cb11fa2aba08d96628169d02c2996f3267c531983da1c4dd74ec`, `7b52870b17ad0c91f87bbb8da71e111ddda9a503603c98757430332a106ab8b7`이다.

### 독립 승인 브라우저와 복귀 후 새 로그인

`c6ab1da`에서 실제 EC2→Compute Engine 이전과 EC2 복귀를 브라우저에서 별도 승인했다. 실제 양쪽 앱, 별도의 DB 자격과 TLS, 두 차례 HAProxy 재시작을 확인했다. 이전 중 접수한 주문은 GCP에서 확정됐고 AWS 복귀 후에도 확인했다. 복귀 중 접수한 주문도 AWS에 한 건만 확정됐다. 이전측 자격을 목적지 DB에서, 목적지측 자격을 복귀한 DB에서 각각 거부했다. 브라우저의 최초 사용자 세션이 만료되어 마지막 화면 판정은 실패했다. 전용 AWS·GCP 자원 회수는 완료됐다. 실행·업무 보고서는 `local-dev-records/sova-dec15-next.dGIJIc/cloud-database-connect-fence/aws-to-gcp/browser`에 있으며 SHA-256은 각각 `9634279e677ca4965e25d314d085d5928189b5ee0df25a3e39c3b15af83ef5d3`, `7aabc4d136ebdf61eea263ffbd1193b40d1baf76fa4017cc68f2794da0700c59`다.

`8ff1969`에서 기존 인증 시간 재설정 없이 작성자와 승인자가 새 브라우저 로그인 뒤 동일 복귀 계획을 읽게 했다. 별도 로컬 Chromium·Keycloak·HAProxy와 실제 TLS PostgreSQL 시험에서 네 차례 PKCE 로그인, 이전·복귀 각 한 번의 실행 접수, 복귀 결과와 주문 네 건을 확인했다. 로컬 실행의 첫 로그인은 그때까지 유효했다. 전용 DB와 인증 환경을 회수했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/browser-return-new-login/local`의 실행·업무 보고서 SHA-256은 각각 `902e3d1ba38afe18eafe0adbb310b4b947dffc1166334d41083997354666b851`, `72ac1b76ba5e3cbc0b7df3bfceecfc3a38eb4f280d6489938e6ce7c6970df096`이다.

같은 `8ff1969`에서 GCP Compute Engine→AWS EC2→Compute Engine을 실제 Chromium으로 실행했다. 양방향 별도 승인과 새 로그인 뒤 복귀 화면을 확인했다. 확정 주문 네 건을 대조했고 두 단계의 HAProxy 재기동 뒤에도 같은 주소를 사용했다. 중간 확인 시간을 포함한 쓰기 정지 상한은 34.112초와 29.645초였다. 양쪽 전용 클라우드 자원과 로컬 키, 로컬 인증·DB 환경을 회수했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/browser-return-new-login/gcp-to-aws/browser`에서 실행·업무 보고서 SHA-256은 각각 `1d920e28de5dff46faf36e8e74915e3717e196663a346cd8aa4ad51a06d7efc8`, `31990060f5933ed4419ce12b42f4cb22094c72d9c519a388dd8e71a314b95f7b`다.

`667cef2`에서는 실제 세션의 만료까지 기다린 뒤 같은 브라우저에서 다시 인증했다. 콘솔은 같은 테넌트·운영자에게 허용된 복귀 계획을 서버에서 조회했다. 이전·복귀의 실행 접수는 각각 한 번이었다. Chromium·Keycloak·HAProxy·독립 TLS PostgreSQL을 사용한 로컬 시험에서 확정 주문 네 건을 대조했다. 쓰기 정지 상한은 1.353초와 1.978초였고 전용 DB를 회수했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/workspace-expired-session-retry/local`의 실행·업무 보고서 SHA-256은 각각 `15b8e6a2d00bb202bdf7a479ee225150971d5ee50ca05b414b67e8037a708546`, `67b8bbc28d19c3fa08bbbeec5be5454010c0241bc1f29714fe1a75819818c83d`다.

같은 `667cef2`로 실제 AWS EC2→GCP Compute Engine→AWS EC2도 재실행했다. 세션 만료 후 같은 Chromium 창에서 비밀번호 재인증을 거쳐 기존 복귀 계획과 최종 상태를 복구했다. 중복 접수 없이 확정 주문 네 건을 대조했다. 실제 HAProxy 재기동과 중간 확인 시간을 포함한 쓰기 정지 상한은 28.886초와 29.796초였다. 양쪽의 전용 자원, 로컬 접속 키, 시험 DB를 회수했다. 이 실행은 전용 시험 경로의 데이터·브라우저 증거를 제공하며, 고객 Edge의 무중단 목표는 별도의 측정으로 판정한다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/workspace-expired-session-retry/aws-to-gcp/browser`에서 실행·업무 보고서 SHA-256은 각각 `a52c2cc113706df2ecf6e461565cc548a5b53b72db78cbdbe89ed3ee05a50aae`, `e9811ec9f178f9725c12ff666ec04245e0d012b2f12f36e66d6135e54590bbe5`다.

## AWS에서 GCP로 옮기는 동안 주문과 승인 확인

브라우저 검증기의 `--journey-online-cdc`는 개인 AWS EC2와 GCE를 같은 실행에 등록한 경우에도 사용할 수 있다. GCE의 PostgreSQL 구독자는 자기 VM의 루프백 중계로 AWS의 등록 DB에 연결한다. 구독자에 등록한 AWS CA와 인증서 이름을 검증하고, AWS 복제 역할의 자격은 전용 VM의 PostgreSQL만 읽을 수 있는 파일에 둔다. 인증과 계획 승인에는 기존 브라우저 경로를 사용한다. [PostgreSQL 구독 계약](https://www.postgresql.org/docs/17/sql-createsubscription.html) · [OpenSSH 루프백 포워딩](https://man.openbsd.org/ssh)

이 시험은 승인 뒤 복제를 시작하고, 출발지가 쓰기를 받을 때 발생한 주문 세 건이 목적지에 들어오는지 먼저 확인한다. 이어서 쓰기 권한 전환 중 새 주문을 접수하고, 목적지가 쓰기를 받은 뒤 DB 영수증을 대조한다. 구독의 원본·TLS 연결과 시험 전용 출발지 복제 역할을 확인하고 구독·슬롯·발행의 부재를 재조회한다. 등록된 두 방향의 지원과 실제 이전 결과는 실행별 증거를 따른다.

12월 16일 `bf751e9`의 실제 AWS EC2→GCP Compute Engine 실행은 위 조건을 검증하고 안정화까지 마쳤다. GCE가 사설 TLS 구독으로 AWS에 연결했고 출발지의 복제 읽기 역할을 확인했다. 확정 주문 6건, 전송 실패와 미확정 주문은 각각 0건, HTTP 오류 응답은 1건이었다. 쓰기 정지 관측 상한은 하네스의 확인 구간을 포함해 30.714초였다. HAProxy를 재시작한 뒤 목적지 응답을 읽었다. AWS·GCP의 전용 자원과 접속 키, 시험 DB를 회수했다. `browser-online-aws-gcp-current/results`의 `run.json`과 `workspace-user-journey-complete.json` SHA-256은 각각 `15cf4d902dbd4990b94ae1d5837c3c80cbaec414ac3c0eeebfc84378d58e62df`, `da75f7ad2c271217097f56d61e957e6c9d5d3d845fe193fc49deea335d8b7892`다. [여섯 테마 검증 기록](six-theme-acceptance-2026-12-16.md#온라인-복제-이후-브라우저에서-출발지-복귀)

`9672798`에서는 GCE→AWS EC2 방향을 실제 브라우저에서 재검증했다. AWS 구독자가 GCE의 등록된 읽기 역할을 이용해 사설 TLS 중계로 연결했고, 쓰기 정지 전 세 주문이 AWS에 도착했다. 확정 주문 6건, 전송 실패와 미확정 주문 각각 0건, HTTP 오류 응답 1건을 확인했다. 쓰기 정지 상한은 하네스 확인을 포함해 45.597초였다. 활성 AWS 앱의 경로와 상대 DB 자격 거부를 확인했다. 양쪽 전용 자원과 접속 키, 시험 DB를 모두 회수했다. `browser-online-gcp-aws-current/results`의 `run.json`, `workspace-user-journey-complete.json` SHA-256은 각각 `ded32c87c879a5aa37b9fbeeb9d50451957e6c7e44817e7cce8db4adca1a86b8`, `35899cdbd9de73a85d17471eecb2c206d4254cd22a43e93f167f24eb223fedd6`이다.

### 쓰기 정지 구간의 단계별 관측

두 브라우저 실행에서 쓰기 정지 요청부터 독립 경로 확인까지 30.714초와 45.597초가 걸렸다. 같은 실행기의 단조 시계에서 `apply_final_changes`의 시작부터 효과 원장 기록까지는 각각 7.779초와 12.467초였다. 이 구간에는 복제 확인, 데이터·시퀀스 대조와 전용 복제 객체 정리가 포함된다. 두 측정에는 환경 준비와 별도의 승인 대기가 포함되지 않았고, 전체 쓰기 정지 관측에는 전환 중 수행한 시험 확인이 포함됐다. 두 실행에서 시간을 한 번씩 재므로 차이의 원인을 한 공급자나 한 작업으로 확정하지 않았다.

### 복귀 시험의 SSH 대상 확인

`89c4fa9`의 별도 AWS→GCE→AWS 실행은 GCE의 시리얼 등록값과 IAP 연결에서 확인한 SSH 호스트 키가 달라 목적지 앱 배포 전에 멈췄다. 이전·복귀는 실행하지 않았고 양쪽의 전용 네트워크·VM·키를 회수했다. 최초 실행의 `browser-online-aws-gcp-failback/results/run.json` SHA-256은 `e661e8a33859c2b9ad0a159c8d154d0e07b3b0a2e8fb810bfd24196832953a29`다.

`4762238`은 전용 GCE VM에서 시험용 호스트 키를 만들고 SSH가 해당 키로 다시 열린 뒤에만 공개 키를 등록한다. 등록 요청은 실제 인스턴스 ID와 실행 표식을 확인한다. 같은 실행에서 서로 다른 공개 키가 보이면 접속 전에 실패한다. OpenSSH는 연결 시에도 등록 키를 엄격히 비교한다. AWS의 초기 구성 스크립트는 바이트 단위 대조를 통과했다. 공급자 범위와 키 조건 시험 36개가 통과했다. [Compute Engine 게스트 에이전트 구성](https://docs.cloud.google.com/compute/docs/images/manage-guest-agent) · [OpenSSH 호스트 키 확인](https://man.openbsd.org/ssh)

같은 `4762238`로 실제 AWS EC2→GCE→AWS EC2를 재실행했다. AWS가 쓰기를 받는 중 발생한 주문 세 개가 GCE에 복제됐다. GCE에서 받은 신규 주문은 별도 복귀 승인 후 AWS에서 조회됐다. 브라우저는 세션 만료 뒤 재인증해 같은 복귀 계획을 다시 확인했고 HAProxy를 재시작한 후에도 같은 HTTPS 주소에서 주문을 처리했다. 복귀한 AWS DB는 GCE의 업무 자격을 거부했다. 각 쓰기 정지 구간의 `202` 접수는 활성 DB에서 확인됐다. 여덟 번의 제출에서 논리 주문 일곱 개를 모두 확정했고 HTTP 오류 응답 한 건, 전송 실패와 미확정 주문 0건을 기록했다. 경로 확인까지의 상한은 전환 26.449초, 복귀 26.595초였으며 시험 확인 대기를 포함한다. 전환은 `WATCH` 중 복귀했고 운영 자격은 발급하지 않았다.

양쪽 전용 자원과 키, 전용 DB를 회수했다. 비공개 원문은 `browser-online-aws-gcp-failback-key-retry/results`의 `run.json`과 `workspace-user-journey-failback.json`에 있다. SHA-256은 각각 `2f706b6ad871fd1aa94ab47fdc6dc6e32db2e0e72e062503c1a266ae3eef2e7c`, `c5ef30b80dbce9bd3692283f3ada02d6bea8f87520f26ad7af30eac0ad902b24`다.

## AWS·GCP DB 페어의 서명된 주문 부하 검증

네이티브 검증기의 `--intake-cloud-pair`는 AWS와 GCP에 각각 한 실행 전용 PostgreSQL을 준비한다. 예시에서 AWS가 출발지다. GCP 출발 시험은 출발지와 목적지의 공급자 옵션을 바꿔 새 경로에서 실행한다. 등록한 두 DB가 사설 TLS로 복제하며, 제어 DB와 주문 HTTPS 실행기는 검증 호스트에서 실행된다. 클라우드 애플리케이션 진입점과 복귀는 위 브라우저 검증에서 확인한다.

```bash
python tests/qualification_native_postgres.py \
  --postgres-bin "$SOVA_POSTGRES_BIN" --postgres-sha256 "$SOVA_POSTGRES_SHA256" \
  --initdb-sha256 "$SOVA_INITDB_SHA256" --security-source "$SOVA_PINNED_SECURITY_SOURCE" \
  --suite intake --profile moderate --independent-intake-gateway \
  --intake-clients 4 --split-status-pool --batch-intake-status --prewarm-intake-writers \
  --intake-status-start-delay-ms 62 --capture-intake-client-evidence --intake-program-gate \
  --intake-cloud-pair --journey-aws-artifacts "$SOVA_TRIAL_DIR/aws" \
  --journey-target-gcp-artifacts "$SOVA_TRIAL_DIR/gcp" --artifacts "$SOVA_TRIAL_DIR/results"
```

이 명령은 개인 AWS와 GCP에 과금 자원을 만든다. 두 공급자 자격과 고정 PostgreSQL 도구를 준비한 뒤 기존에 만든 비공개 절대 경로를 `SOVA_TRIAL_DIR`에 지정한다. 공급자 영수증 경로는 실행마다 새로 사용한다. 각 공급자 자원의 부재와 임시 접속 키 회수가 확인돼야 실행기가 성공을 반환한다.

위 명령에 `--intake-cloud-preflight-only`를 추가하면 양쪽 계정·프로젝트, 이미지, 시험 자원의 기존 등록 여부와 AWS 접속 역할을 읽는다. 로컬 DB와 두 클라우드 자원을 시작하기 전에 종료한다. 실부하 모드에서도 양쪽 읽기 결과가 준비 조건을 충족해야 다음 단계로 넘어간다. 기존 EC2 Instance Connect 서비스 역할이 없으면 중단한다. 해당 계정의 임시 역할 사용이 승인된 별도 시험에는 `--journey-allow-temporary-aws-role`을 지정할 수 있다. 사전 점검에서 이 옵션을 함께 써도 역할을 만들지 않는다.

`cloud_preflight_ready`는 읽기 조건을 충족해 실행을 시도할 수 있음을 뜻한다. 사전 점검 결과의 `passed`와 `qualification_issued`는 모두 거짓이다. 점검과 실제 부하에는 별도 결과 폴더를 사용한다. GCP에 `gcp_personal_project_required`가 표시되면 승인된 개인 프로젝트를 `SOVA_GCP_TRIAL_PROJECT`에 지정한 뒤 사전 점검을 다시 실행한다. 이 경우 GCP API는 호출하지 않고 AWS의 읽기 결과는 별도로 남긴다.

검증기는 쓰기 차단 중 제어 원장의 접수 기록을 읽고, 발행기별 주문 일지와 목적지 DB의 금액·영수증을 독립 조회 계정으로 대조한다. 검증자 서명은 같은 계획의 HTTPS API에 제출된다. 데이터 대조, 등록 실행 결속, 전송·완료·쓰기 정지 예산을 모두 충족해야 통과한다. [12월 18일 AWS→GCP 실부하 실행과 전환 보류](six-theme-acceptance-2026-12-16.md#12월-18일--aws에서-gcp로-옮길-때-쓰기-정지-계약-확인)

## 사설 관리형 DB 브라우저 검증

`3d716b0`에서 AWS RDS와 Cloud SQL의 사설 TLS 연결에 전용 HTTPS 주문 앱을 연결했다. 앱의 첫 주문에서 PostgreSQL 기본 키 충돌(`23505`)과 HTTP 503을 관측해 이전을 시작하지 않았다. 관리형 어댑터 시험 데이터는 주문 ID 1~50을 직접 넣지만 시퀀스 시험을 위해 다음 값을 별도로 두었다. 브라우저용 초기 데이터에 한해 다음 주문 ID를 기존 데이터의 최댓값 이후로 맞췄다. 실제 실패 증거는 `local-dev-records/sova-dec15-next.dGIJIc/private-managed-workspace.CvayHl/trial/browser`에 있다. 실행·업무 보고서 SHA-256은 `f3bbcc1f3e023899e695af64031ef2f871418e8f41f030637a31fe317dc579c3`, `ebed290a21a1d608c8f323f66ca5a22016a88429661ec217c2cf4ee9e0d4c8d0`이다.

`3e4b340`의 재시험에서 개인 AWS RDS→GCP Cloud SQL→AWS RDS를 완료했다. 로컬 Chromium, Keycloak, HAProxy 및 두 주문 앱이 두 실제 관리형 PostgreSQL에 검증된 사설 TLS로 연결됐다. 이전과 복귀를 별도 승인했고 이전 뒤 받은 신규 주문을 복귀 뒤 RDS에서 확인했다. 일반 HTTP 주문 4건을 독립 조회로 대조했고, 각 쓰기 차단 때 받은 HTTP 202 주문은 전환 후 동일한 영수증으로 한 번씩 확정됐다. 두 방향에서 상대 DB의 업무 자격이 거부됐다.

경로 확인까지의 쓰기 정지 상한은 이전 34.743초, 복귀 30.920초였다. 이 표본은 전용 시험의 확인 구간을 포함하며 고객 운영 SLO를 발급하지 않았다. 실행 뒤 전용 RDS·Cloud SQL, 접근 중계·네트워크, 시험 키가 사라진 것을 조회했다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/private-managed-workspace-rerun.0ARztL/trial`에 있다. 실행·브라우저·업무 보고서 SHA-256은 각각 `09ca8b13ae16141d6105adb12cec071720403fd5977810a9006c5fc1603fd96c`, `393002dff3f5374750dd1b2e9164e91d834070143b62845d04294837b0c0f48f`, `8949755160f7af04c9020fb4ab1aa51d471d5316eb6ade82e6e915f7915819f4`다. 첫 실패 뒤에도 전용 자원을 모두 회수했으며 해당 실행의 SHA-256은 `2f05128e8513609b78c6d504b7eb35326f9114a7621276a62821fbfb37bf2298`이다.

`c95cb92`의 GCP Cloud SQL→AWS RDS→Cloud SQL 시작 방향도 같은 브라우저와 다른 계획으로 검증했다. 두 방향 모두 독립 승인을 거쳤으며 업무 주문 4건을 확정했다. 보호된 구간에 접수한 주문은 한 건씩 확정됐고 양쪽 DB에서 서로 다른 업무 자격을 사용했다. 이전과 복귀의 경로 확인까지 각각 32.408초와 24.530초가 걸렸다. 쓰기 정지 관측에는 하네스의 상태 확인 대기가 포함됐다.

최초 정리 보고서는 AWS 중계용 자원의 부재를 확인하지 못해 실패로 남겨 두었다. GCP 정리는 그 실행에서 완료됐다. 동일 시험 태그와 영수증으로 AWS 정리를 재실행한 별도 기록에서는 RDS, 보존 백업, 중계 자원, 네트워크, 임시 역할 및 접근 키가 모두 부재였다. 첫 정리 실패의 내부 원인은 확정하지 못했다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/private-managed-workspace-gcp-first.E2s611/trial`에 있다. 최초 실행 보고서, 브라우저 업무 보고서, 최종 AWS 회수 및 GCP 회수의 SHA-256은 각각 `28e559a90872c7db1a2fbd75cc8cc883bf59f2677aeadefe0a28db4cbcb93add`, `9b80e7a4cd1cb878ad9838cbb6260065380939e1338ea4fecc8cef110ab8811d`, `8e73c834e786ebb6035d5318567648d081fd152e064aa050ff22a44d70221487`, `407e62fc4e1adfe4c45f93d83f5f417602fd9158ffb0cb4c641b2fa8ae84b6f8`이다.

### 이전을 다시 실행하지 않는 사설 자원 회수

통합 시험은 공급자별 완료 상태와 각 정리 시도를 저장한다. 부재를 확인하지 못한 경우 같은 소유 범위를 한 차례 더 확인한다. 완료된 실행은 승인된 개인 GCP 프로젝트와 양쪽 원래 영수증을 사용해 정리를 다시 실행할 수 있다.

```bash
export SOVA_GCP_TRIAL_PROJECT="<시험에 등록한 개인 프로젝트>"
python infra/personal-journey/qualify_private_managed_workspace.py \
  --cleanup-only --artifacts /private/completed-managed-trial
```

정리 중에는 같은 경로에 둘 이상의 정리 실행이 들어갈 수 없다. 명령은 완료된 시험의 범위, 실행 표식, 계정과 프로젝트만 사용한다. 기존 종합 실행 기록은 보존하며 재확인은 `cleanup-reconciliation.json`에 따로 기록된다. `4b4a319`의 실제 재확인에서 양쪽 전용 자원 부재가 모두 확인됐다. 생성한 자원은 0개다. 재확인 SHA-256은 `43aa7a495cc6536722e93e1be3aa9fa1c13d84183ccbe2363babdb195887fad1`이다.
