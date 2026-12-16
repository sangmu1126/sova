# 보안·거버넌스와 워크로드 시각화

상태: 목표 계약. 공통 통제 판정·독립 보류·해제·실행 게이트의 첫 구현은 [실행 계약](../security-governance.md)에 정리한다. 기존 AWS SG 시험과 로컬 프로세스 격리 프리뷰는 통합 보안 제품의 완료가 아니다.

## 공통 통제와 실제 집행

권한·암호화·네트워크·비밀·감사·정책 준수·backup·신뢰 복구라는 보호 목적을 공통 모델로 둔다. provider 기능명과 통제 의미를 동일시하지 않는다. IAM/SCP/RBAC/NetworkPolicy 등의 차이와 적용 범위를 기록하고 실제 허용·거부 시험을 연결한다.

근거는 수집 주체·자원 revision·수집 시각·유효기간·policy revision·시험 조건과 함께 보존한다. 충족·위반·미확인·예외를 분리한다. 필수 통제의 unknown·만료는 실행을 막는다. 예외는 승인자·목적·범위·보완 통제·만료가 필요하다. 신규 승인으로 기존 보안 보류를 조용히 지우지 않는다.

## 자격 증명·테넌트 경계

제어 API는 사용자·조직·앱 인가를 수행한다. DB FORCE RLS는 방어 계층이며 공유 DB 자격을 탈취한 공격자까지 차단한다고 주장하지 않는다. 고객별 credential broker는 작업·자원·시간을 제한한 단기 역할을 실행기에만 제공한다. 앱·agent·빌드에는 관리 권한을 주지 않는다.

Secret은 값 대신 참조를 기록하고 workload별 최소 접근·회전·폐기·감사·break-glass를 시험한다. namespace·접속 역할만으로 CPU·메모리·I/O나 관리 권한까지 격리했다고 주장하지 않는다. 더 강한 요구에는 전용 노드·클러스터·DB·키·고객 경계를 후보로 비교한다.

12월 15일 `e37e42d`에서 테넌트 간 로그인·갱신 토큰 거부는 인증 서버가 HTTP 400과 OAuth `invalid_grant`를 함께 반환한 경우에만 인정하도록 바꿨다. 클라이언트 미등록, 탐색 불일치, 속도 제한과 서버 오류는 미확인으로 남긴다. 실제 로컬 Keycloak의 두 영역에서 각각 정상 로그인과 토큰 갱신을 확인하고, 영역을 바꾼 요청 두 건이 `invalid_grant`로 거부되는 것을 확인했다. 별도의 미등록 클라이언트는 `invalid_client`였으며 격리 증거로 사용하지 않았다. 시험 서버를 회수했고 실제 실행 요약의 SHA-256은 `ddd3e4a08548ab68c5bb5f9cfb72a82670119098e57e9a930977f6d1e2fbded6`다. 단위 시험 20개가 통과했다. [OAuth 2.0 토큰 오류 응답](https://www.rfc-editor.org/rfc/rfc6749.html#section-5.2)

`bcc0d37`에서 합성 로그인과 갱신 시험의 토큰 주소를 발급자의 HTTPS 주소·포트·영역에 결속했다. 로컬 시험의 루프백에서는 평문 연결을 허용한다. 다른 주소·포트·영역이나 평문 경로를 발견하면 시험 자격을 보내지 않는다. `75e27d6`은 ID 토큰의 앱 수신 대상과 주체, 시각을 검사한다. 복수 수신 대상은 사전 등록과 검증하는 앱에 맞는 `azp`가 필요하다. 합성 응답 단위 시험 36개가 통과했고, 고정된 같은 리비전의 실제 Keycloak 두 영역에서 로그인·갱신 정상 대조군 네 건과 교차 영역 거부 두 건을 다시 확인했다. 온프레미스 시험 서버를 회수했다. [OIDC 발급자와 토큰 주소](https://openid.net/specs/openid-connect-discovery-1_0.html#ProviderMetadata) · [OIDC 수신 대상 검증](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation)

`afe9ef7`은 목적지에서 거부한 것과 동일한 갱신 토큰을 원본에서 실제 사용하는 정상 대조군을 요구한다. 정상 대조 결과의 주체가 해당 로그인과 일치해야 한다. `24bb03f`는 원본 의존성 차단의 근거를 허용된 연결 불가 증상 또는 명시적인 발급자 거부로 제한한다. 비밀번호 오류, 가짜 발급자, 서버 오류는 차단 성공으로 세지 않는다. 단위 시험은 각각 38개와 44개를 통과했다.

고정된 `24bb03f`의 전용 Keycloak 두 영역에서 원본 갱신 토큰의 목적지 사용이 거부되는 동안 동일 토큰의 정상 원본 갱신을 확인했다. 그다음 원본 영역을 끄자 원본 discovery는 HTTP 200, 토큰 발급은 HTTP 403 `access_denied`였고 목적지 로그인은 계속 성공했다. 전용 컨테이너를 회수했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/keycloak-exit-current.t4QKq6/report.json`이며 SHA-256은 `4d3cb483441de24506b8f8ff636f15318e36c13aa143c0854c3d340a897acf2e`다. 이 시험은 로컬 발급자의 명시적 거부 사례를 확인했다.

`79b6176`부터 Sova API는 공개키 응답의 크기와 키 수를 제한한다. RS256 검증에 사용할 수 있는 키를 고르고, 같은 ID를 가진 검증 키나 올바르지 않은 키 응답이 최신이면 인증을 보류한다. 공개키 캐시의 만료는 벽시계 변경에 영향을 받지 않는다. 만료 후 발급자 응답이 올바르지 않으면 이전 키로 인증하지 않는다. [JSON Web Key](https://www.rfc-editor.org/rfc/rfc7517.html) · [JSON Web Token Best Current Practices](https://www.rfc-editor.org/rfc/rfc8725.html)

`9f50446`에서 실제 Sova API 프로세스와 TLS 공개키 서버로 제한을 넘는 응답과 중복 키가 HTTP 503이 되는 것을 확인했다. 발급자를 정상화한 뒤 같은 API가 재시작 없이 인증을 다시 처리했다. 출발지·목적지·제어 TLS PostgreSQL을 각각 실행한 시험에서는 API 재시작 뒤 승인 기록을 읽고, 별도 승인으로 복귀한 뒤 목적지에서 쓴 주문을 원본에서 조회했다. 시험 네 건과 DB 회수를 확인했다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/issuer-native-retry/service-runtime/run.json`, SHA-256은 `6a1cbd8f8f09ca2aadfe95bf029f7500960192f147cd834b28fdc72ca50e9584`다. 공개키 발급자는 전용 로컬 시험 서버였다.

## 동적 지도와 사고 대응

지도는 그래프에 등록된 실제 자원 식별자·상태·관계와 관측 이벤트로 생성한다. 고정 A~F 또는 게임 전용 노드를 사용하지 않는다. 서비스·DB·queue·worker·Secret·AI·진입점을 상황에 맞게 표시한다.

| 표시 | 근거 |
| --- | --- |
| 흐르는 호출 | 실제 span·응답·호출 기록 |
| 선언된 연결 | 설정·인벤토리의 관계, 실측 트래픽과 다른 선 |
| 잠재 영향 | 역방향 의존 그래프, 실제 장애로 확정하지 않음 |
| 확인된 이상 | 자원에 결합한 알림·실패와 수집 시각 |
| 격리 적용 | 승인한 효과·provider readback·차단/관리 경로 시험 |
| 미확인 | 수집 지연·만료·통신 단절·불명확한 외부 효과 |

대응은 `탐지 신호 → 증거 보존 → 영향·공유 자원 확인 → 범위와 정책 검토 → 승인된 격리 → readback → 복구/재배치 제안 → 독립 재검증`이다. 단순 노드 인접성만으로 주변 서비스를 자동 차단하지 않는다. 공유 SG·namespace 전체 정책은 영향 범위를 별도 승인한다. 관리·관측·복구 경로를 보존한다.

감염이 의심된 실행본을 그대로 목적지로 복사하지 않는다. 검증한 깨끗한 산출물, 재발급 신원, 데이터 검사와 신뢰 복구 조건으로 재배치한다. 격리 해제는 다른 권한·근거가 필요한 독립 행위다. 자격을 통과한 사전 승인 범위 밖에서는 운영자에게 제안한다.

전용 Kubernetes 응답 검증은 동일한 정책 UID·계획·워크로드 선택자와 정책 목록을 확인한다. 신규 연결 실패를 측정하기 전후에 원본 Deployment가 현재 세대의 복제본을 모두 준비한 상태인지도 확인한다. 원본이 내려갔거나 상태가 이전 세대에 머물면 격리 적용은 미확인으로 기록한다. 이 결과는 관측한 신규 연결 경로에 한정한다. 기존 세션 종료와 목적지별 발신 제한은 각각 독립 검증이 필요하다.

소유권 변경·정책 교체·원본 준비 실패를 포함한 보안 및 전용 대응 회귀 237개를 통과했다. 로컬 루프백은 실제 HTTP와 감사 기록을 확인했다. 클러스터 배치에서의 정책 관측은 별도 실행으로 기록한다. [격리 readback 회귀](../../tests/security/unit/test_response_selector.py)

### 실제 Kubernetes에서 선택한 연결의 차단과 복구

12월 15일 `5b1ba75`의 전용 kind 클러스터에서 API·작업자·이웃 서비스와 독립 확인 Pod를 실행했다. 확인 요청마다 고유 값을 보내고 응답 Pod의 UID와 같은 값이 돌아오는지 확인했다. API에서 작업자로 가는 접속을 유지하면서 API에서 이웃 서비스로 가는 새 연결만 차단했다. 별도의 허용 정책을 추가하면 해당 연결이 다시 열렸고, 그 정책을 제거하자 다시 차단됐다. 정책 한 건의 존재만으로 연결 차단을 판정할 수 없다는 동작도 실측했다. [Kubernetes NetworkPolicy 적용 방식](https://kubernetes.io/docs/concepts/services-networking/network-policies/)

API만 격리했을 때 작업자·이웃 서비스는 응답했다. 작업자까지 격리한 경우에도 독립 확인 Pod에서 이웃 서비스에 접속할 수 있었다. 정책을 제거하면 여섯 경로가 모두 회복됐고 이전과 같은 Pod UID를 확인했다. 시험은 신규 TCP·HTTP 연결을 대상으로 했다. 같은 클러스터에서 PostgreSQL 연결 통제 시험 8개도 통과했다. 등록한 Kubernetes 클러스터 신원, 클라이언트 인증서가 없는 접속의 거부, DB 종료, 전용 노드와 DB 파일 회수를 확인했다.

초기 실행은 OCI 인덱스·ARM64 매니페스트와 이미지 설정의 digest를 혼용해 워크로드 확인 전에 멈췄다. 세 값과 실제 Pod를 별도로 대조한 실행으로 위 결과를 확인했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/kind-verified-oci.rK0Lft`다. 연결 대조 보고서 SHA-256은 `d86413bb6f790a5d54715e08ab4383c86d8f3dc0b8068fe8171896e6aa994a32`, PostgreSQL 시험 보고서는 `5db14ebd76237a4e81907e1ead2850cf6217ec427d73dc62f65262a59a7e1cd9`다. 운영 장비와 외부 인터넷 목적지의 정책 인수는 별도다.

## 감사와 운영 시험

승인·정책·외부 효과·실제 결과·복구·예외·관리자 접근을 감사 저장소에 연결한다. 서명·보존 잠금·접근 분리·키 회전과 복원 시험을 수행한다. OTel 로그만으로 불변 감사 원장을 대체하지 않는다.

교차 tenant, Secret 접근, 범위 밖 변경, 정책 만료, worker 중복, 응답 유실, 보류 우회, 감사 단절, 키 유출·폐기, 실제 데이터 유출 경로를 시험한다. 독립 리뷰와 운영 절차·사고훈련을 운영 자격의 일부로 둔다.

## 2026-11-02 여섯 영역 연결

`1118a3c`에서는 여섯 테마 통합 게이트를 사용하지 않는 이전에서도 보안 보류 해제 전에 수집한 양쪽 보호 통제 증거를 제외한다. 실제 TLS PostgreSQL에서 기존 버전은 보류 해제 직후 통과 상태를 표시했다. 수정본은 기존 증거를 미확인으로 표시하고 원본 쓰기 정지 명령을 발송하지 않았다. 새 신뢰 서명을 양쪽에 등록한 뒤 통제 비교와 이전을 끝냈다. 통제의 개별 관측은 시험 입력이고 DB·실행 원장·읽기 화면의 API 응답은 실제였다. `7c7a272` 회귀 네 건과 콘솔 138개가 통과했다. 두 DB 보고서는 `local-dev-records/sova-dec15-next.dGIJIc/{protection-hold-baseline,protection-after-hold}/protection`에 있다. SHA-256은 각각 `2a6d0ea382a1843afaa785a7e4b3b0b2e1570f4fdf58ec37d5f7e0360cbd2b77`, `2cd80a1147c7f964610e4176e75e468e69b81eb0fe12a15b84f8e2c8af1358e0`다.

이전 readiness 조회는 출발·목적지 양쪽 권한을 확인한 뒤 근거를 읽는다. gate 입력은 유한한 typed tuple이며 필수 의무 누락·버전/범위/revision 불일치·만료·모호한 최신 근거를 통과시키지 않는다. 기존 독립 보류·분리 해제·실행 직전 권한 확인을 유지한다.

목적지 구독 검사에서는 app DB의 제한된 migration-owner 함수를 사용해 observer에 `pg_subscription.subconninfo` 조회 권한을 주지 않는다. 함수·소유자·scope·연결 설정 변조를 실제 임시 DB에서 거부했다. 이는 기업 IAM·독립 credential broker·임의 악성 tenant 격리 전체의 운영 자격을 대체하지 않는다.

### 여섯 테마 판정과 저장 근거 결속

등록된 이전 프로그램의 근거는 대상 리소스·검증기 버전·정책 리비전·서명에 더해 현재 프로그램 SHA-256과 서비스 계약 SHA-256을 결속한다. 검증기는 `bind_program_observation`으로 정리한 관측을 `PostgresEvidenceObservations`에 저장한 뒤, 반환된 원문 해시를 서명 기록의 `artifact_digest`에 넣는다. 기존 범용 검증 기록은 기존 실행기에 그대로 남는다. 여섯 테마의 운영자 읽기 모델은 프로그램과 계약에 결속된 근거만 집계한다.

테넌트 범위와 원문 해시를 읽을 때 다시 확인한다. 최신 기록의 원문이 없거나 다른 출발지·계약·의무를 검증했으면 해당 항목을 미확인으로 표시한다. 그보다 오래된 통과 기록은 이 판정에 쓰지 않는다. 다른 변경이 없는 별도 의무의 판정은 유지한다. 콘솔은 관측 본문을 표시하지 않는다.

TLS PostgreSQL에서 같은 목적지의 다른 출발지 관측, 계약·의무 불일치, 원문 없는 최신 서명, 서명자 회수, 정상 새 근거 재검증을 확인했다. Chromium·Keycloak 브라우저 시험 11개도 통과했다. 시험에는 통제된 관측 자료를 사용했다. `local-dev-records/sova-native-program-artifact-20261207-b`와 `local-dev-records/sova-native-program-artifact-browser-20261207-a`에 실행과 정리 기록을 보존했다.

운영 콘솔에서 현재 확인된 검증 근거의 SHA-256, 검증기 버전, 관측 시각을 직접 확인할 수 있다. 등록 목록의 검증기와 다르거나 근거가 보고서보다 먼저 만료되면 해당 응답을 통과로 표시하지 않는다. TLS PostgreSQL과 Chromium·Keycloak을 사용한 시험 11개에서 원문 해시 표시, 다른 앱의 기록 비표시, 로그아웃 뒤 화면 정리를 확인했다. 기록과 화면은 `local-dev-records/sova-program-visible-proof-20261207-b`에 있다.

12월 15일 `d547c0c`에서 최신 서명 근거·신뢰 상태·서비스 계약을 응답 직전에 다시 확인한다. 처음 읽은 뒤 근거가 바뀌면 해당 요청은 미확인으로 끝내고 다음 조회에서 새 근거를 평가한다. 실제 TLS PostgreSQL에 이전 근거를 읽은 직후 다른 구성 리비전의 새 서명을 저장한 시험에서, 기존 응답은 먼저 읽은 통과를 반환했다. 수정 후 해당 요청의 보고서를 비우고 다음 요청은 해당 의무를 미확인으로 표시했다. 별도 의무의 유효한 판정은 유지했다. 프로그램 시험 4개가 통과했고 실행 보고서 SHA-256은 `a56960f6b02449dede93a355829f68e7e8c4707e7a6ce8c1a91ff8a98fa49284`다.
## 클라우드 관리 활동 수집

AWS CloudTrail과 Google Cloud Admin Activity에서 등록한 자원의 관리 이벤트를 읽는다. 변경이 발생한 환경과 자원 식별자를 원장에 기록한다. `policy`, `resource`, `unclassified`를 구분한다. AWS는 이벤트 안의 자원 이름이 등록한 이름과 정확히 일치해야 한다. Google Cloud는 등록 프로젝트의 로그에서 정확한 자원 경로 또는 그 하위 경로만 받는다. 서로 다른 타임스탬프에 같은 Google `insertId`가 있는 경우 둘 다 남긴다.

수집기는 조회 페이지가 마지막까지 도착했는지 검사한다. 조회 기간은 최대 24시간이다. 환경의 독립 완전성 기준 시각보다 이전에 발생한 이벤트도 기간 내에서 재조회한다. 로그가 없거나 덜 도착했다고 해서 환경이 변경되지 않았다는 결론을 내리지 않는다. 콘솔은 기록을 보여 주며, 전환 허용에 필요한 완전성 기준은 별도 검증 경로를 사용한다. [AWS LookupEvents](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_LookupEvents.html) · [Google Cloud Logging entries.list](https://docs.cloud.google.com/logging/docs/reference/v2/rest/v2/entries/list)

12월 15일 `f8a6ae6`의 AWS 실제 조회에서는 이미 회수한 전용 버킷의 관리 이벤트 4건을 읽었다. 자원 변경 2건과 미분류 2건이었고 조회용 클라우드 자원을 생성하지 않았다. `f8ce803`의 GCP 실제 조회에서는 IAM 정책 변경 1건과 자원 변경 3건을 확인했다. TLS PostgreSQL 재조회, 다른 테넌트에서의 조회 결과 0건, 새 수집기로 다시 조회했을 때 추가 기록 0건, 완전성 기준을 쓰지 않은 것을 확인했다. GCP 조회 원장의 임시 DB도 제거했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff` 아래 `aws-cloudtrail-bounded.kKKIWh/report.json`과 `gcp-admin-audit-store.1vZfXw/report.json`에 있다. SHA-256은 각각 `a09ecaf66f6bd32d50e8fc37d620bc9568943a6308bebb35bbb84527ec496ece`, `505676eb3910ec230cf444d515d3026bc9d2e959dc9bbc0a1a09fb02e02e3f08`이다.

### 운영자 수집 명령

`sova collect-cloud-audit --registration <등록 JSON> --registration-sha256 <원문 SHA-256> --dsn-file <전용 DB 접속 파일>`은 한 번 조회한다. 실행 환경의 AWS 역할 또는 `--aws-profile`에 지정한 기존 프로필과 등록 계정을 대조한다. Google Cloud는 등록 프로젝트와 실행 환경의 Application Default Credentials를 사용한다. 등록 파일과 DB 접속 파일은 실행 사용자 소유의 `0600` 파일이다. 인증 정보는 등록 JSON에 포함하지 않는다.

수집 명령의 실행 환경은 `uv sync --locked --no-dev --extra postgres --extra aws --extra gcp`로 준비할 수 있다. 한 공급자만 조회하면 해당 공급자 extra와 `postgres`를 설치한다. 현재 공용 제어 서비스 이미지는 `gcp` extra를 포함하지 않는다. Google Cloud 수집기는 이 의존성을 포함한 전용 실행 환경에서 호출한다. 클라우드에는 관리 활동 조회 권한, DB에는 아래 전용 쓰기 바인딩을 각각 부여한다.

등록 JSON은 `provider`, `tenant_id`, `application_id`, `collector_id`, `lookback_minutes`, `resources`를 받는다. `resources`의 키는 공급자가 로그에 기록하는 자원 경로다. 각 값은 `[환경 ID, 자원 UID]` 순서다. AWS는 `account_id`와 `region`, Google Cloud는 `project`를 추가한다. DSN은 호스트명과 인증서를 검증하는 `sslmode=verify-full`과 신뢰할 CA 파일을 지정한다.

DB 운영자는 기존 `sova.service.schema.apply`로 스키마를 적용하고 `grant_external_change_observer`로 전용 로그인에 테넌트·앱·환경·자원·수집기·공급자·만료를 등록한다. 수집 전에 모든 등록 권한을 확인한다. 전용 로그인은 바인딩과 원장이 있는 테이블을 직접 조회하거나 수정할 수 없고, 허용된 `resource`·`policy`·`unclassified` 기록만 추가한다. 바인딩은 최대 30일이다. 운영자는 종료 시 해당 바인딩과 로그인 접근을 회수한다. 프로그램·승인·실행 상태·완전성 기준 변경 권한은 이 로그인에 주지 않는다.

`0e46f67`에서 이 명령으로 실제 개인 AWS·GCP 감사 이력 8건을 독립 TLS PostgreSQL에 적재했다. 기존 서비스 조회로 양쪽 기록을 확인했고, 다른 테넌트·앱은 0건이었다. 다른 테넌트로 등록을 바꾼 명령은 실행을 거부했고 같은 설정으로 다시 실행하면 두 공급자 모두 추가 0건이었다. 운영 계획·승인·실행 효과·완전성 기준 행은 생성되지 않았다. 클라우드 자원을 추가하지 않았고 로컬 시험 DB를 지웠다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/cloud-audit-cli-actual.3pXJ84/report.json`, SHA-256은 `1a55e2767d7438838f9a06099eeffeed295839c3bffb1b3a8f42d311a158a934`다.

호스트명 검증을 저장 어댑터에서도 확인하는 `b23f575`로 같은 두 공급자를 재검증했다. 한 실행은 AWS CLI가 미완료를 반환했다. 원인이 확인되지 않아 별도 기록으로 보존했다. 후속 실행은 동일 원장·서비스·테넌트 조건을 통과했다. 작업 중 실패하더라도 앞서 정상 기록된 관측은 남는다. CLI의 오류는 등록·DB 권한·공급자 연결·조회 및 적재 중 어느 단계에서 멈췄는지만 공개한다. 실행 보고서 `cloud-audit-tls-diagnostic.K2kJ8o/report.json`의 SHA-256은 `f29a309165524b4f44f12a1062a7ae47230dcf2c31b47a82878504d5ab8ceef4`다.

`8976125`에서 이미 회수한 개인 GCP 버킷의 실제 IAM 정책 변경을 새 전용 로그인으로 적재하고 로컬 Keycloak과 Chromium 콘솔에서 확인했다. 실제 기록이 표시됐고 다른 앱의 기록은 숨겼다. 수집 완전성은 `UNKNOWN`으로 유지했고 로그아웃 뒤 인증 상태가 해제됐다. 같은 화면의 비용과 프로그램 자격은 합성 데이터였다. 처음 실행의 화면 시험은 통과했으나 보조 정리 확인기의 인자 오류로 전체 결과는 채택하지 않았다. 확인기를 고친 재실행에서 전용 Keycloak·네트워크·DB가 남지 않은 것도 확인했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/actual-audit-browser-clean.foW2wy`다. 요약과 화면 검증 결과의 SHA-256은 `a92d553449f8ec7dc71e7a57d845ea4e669cde0b3593d3a9120e97f190415cd0`, `e61da253c0759df129d93fb093405bce2655fd27ca0bd119c7ed553f023d1c5a`다.

`78c865b`의 실제 TLS PostgreSQL에서 감사 기록 요청이 권한 행의 잠금을 기다리는 사이 권한이 만료됐을 때, 기존 함수가 잠금 해제 후 기록을 허용하는 경우를 재현했다. `5af245e`는 잠금 해제 뒤 현재 DB 시각으로 권한을 다시 확인한다. 같은 시험에서 쓰기가 거부됐고 권한 회수·다른 범위 거부를 포함한 실제 DB 시험 5개를 통과했다. 별도 DB에서는 기존 기록과 역할을 가진 상태에서 새 마이그레이션만 적용했다. 기존 기록을 그대로 읽었고 같은 요청 재기록은 무시됐으며, 유효한 기존 역할로 새 기록을 쓸 수 있었다. [PostgreSQL 시각 함수](https://www.postgresql.org/docs/17/functions-datetime.html#FUNCTIONS-DATETIME-CURRENT)

기준·수정 시험 XML과 DB 갱신 결과는 `local-dev-records/sova-dec15-production-BxRjzDff`의 `audit-binding-expiry-baseline.ikeRLF/results.xml`, `audit-binding-expiry-verified.HbSN6A/results.xml`, `audit-expiry-db-upgrade.g6lKci/report.json`에 있다. SHA-256은 각각 `85c7d613a9518c8d3a6c69cb04043afafb7ead39b0e61239d9f5c5c698ae70c5`, `d6910b98034d6aa60355335d5e3c50aaa58a287fb1a97f65f9e66f26c40fe17b`, `3355f86a26fcaeeb501e5853fa3b164d33cf6e1d5e7d96b1b25da9ca22b00e78`이다.

`9e939f5`의 실제 두 공급자 조회에서도 같은 8건을 적재했고 각 공급자에서 재실행 결과는 추가 0건이었다. 시험 등록 파일이 다른 사용자에게 읽힐 수 있는 권한이면 명령이 등록 단계에서 거부됐다. 파일을 `0600`으로 만든 재실행에서는 양쪽 서비스 조회와 범위 제한을 통과했다. 실제 컴퓨팅이나 버킷을 새로 만들지 않았고 시험 DB는 제거했다. 원문 `final-cloud-audit-private-reg.yKYi90/report.json`의 SHA-256은 `2b4bf74f2e28a53c2e7f0fd0846a7ef7e87bb560bc53bbe88fa1337e8ac8b3a3`다.

### 독립 발급자와 브라우저 세션 재검증

`dce40f9`에서 가입 대상 발급자의 Discovery·키 주소·서명 키의 결속과 허용된 발급자 주소의 범위를 다시 확인한다. 등록한 두 독립 Keycloak과 TLS 접점의 `d4ccffa` 시험 12개가 통과했다. 개인 Google 프로젝트에는 실제 발급 서명을 추가 요청하지 않았다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/oidc-independent`에 있다. 시험 XML과 전용 자원 회수 보고서의 SHA-256은 각각 `72af19e45dd35a4d6491998ba9d7e27b2b49d55f8fa05b90888518506a4426af`, `913507cf5993d812bf4419505e54ae7d1c3477aba720bd245ae3ef29b6806ace`다.

`3a2399d`의 Chromium·Keycloak·HAProxy·독립 TLS PostgreSQL 시험에서는 정상 이전, 검증 근거가 불분명할 때의 중단, 별도 승인으로 복귀를 다시 확인했다. 브라우저 시험을 확장하면서 누락한 기존 시험 생성자의 테넌트 인자를 복구한 뒤 세 시험이 통과했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/issuer-browser-retry`의 세 실행 SHA-256은 `12cc720fe130950168d335a733552b90f3f25e49550e24378f3ab89214691d1a`, `2d6570baeb84dfc0a31c5fee7dd9fba3523f6187814b306819c440833794203b`, `1887b9bfa3ad0f7949e8dae541980a85579c7422cf8b576e2608551ffb656326`이다.

### Azure 관리 활동을 같은 감사 원장에 기록

`collect-cloud-audit --azure-token-file <개인 파일>`은 등록한 구독·리소스와 최대 하루의 활동 이력을 읽는다. 등록에는 기존 테넌트·앱·수집기와 환경별 실제 자원 매핑을 사용한다. Azure가 다음 페이지에 토큰만 반환해도 같은 API 버전·시간·리소스·선택 필드를 다시 사용한다. 전체 페이지가 등록 범위에 맞을 때 성공한 관리 활동을 정규화하며, 요청 원문·클레임·실제 경로는 원장에 적지 않는다. 관리 로그 조회의 완전성 판정은 계속 미확인이다. [Azure Activity Log 목록과 페이지 응답](https://learn.microsoft.com/en-us/rest/api/monitor/activity-logs/list?view=rest-monitor-2015-04-01)

`7ce9eb8`의 합성 Azure 응답을 이용한 수집기와 CLI 시험 25개가 통과했다. 같은 고정본의 실제 TLS PostgreSQL에서는 지정 자원으로 등록·적재·중복 방지·별도 테넌트 배제를 확인했다. 핵심 회귀 302개가 통과했고 별도 실행 조건이 필요한 5개를 제외했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/azure-activity-readiness-native/core/run.json`의 SHA-256은 `e4b9bd3b621d7ca7f54280b90f0d22a34436e2d4bef671f9a2c9011930a95061`이다. 이 시험에서 Azure 자원 생성과 실계정 호출은 없었다.

### 감사 원장 보존과 복구 대조

운영 DB에는 `grant_lifecycle_audit_export`로 내보내기 전용 로그인에 테넌트·애플리케이션·만료 시각을 등록한다. 민감한 접속 파일에는 TLS 호스트명 검증을 적용한다. 해당 로그인은 원장 테이블과 다른 앱을 직접 열 수 없다. 내보내기는 종료된 최대 24시간 범위에서 커밋된 기록만 읽는다. 한 번에 4,096행까지 처리하고, 상한을 넘으면 파일을 만들지 않으므로 짧은 시간 범위로 나눠야 한다.

등록에는 `tenant_id`, `application_id`, `stream_id`, `window_start`, `window_end`, `max_rows`, `recipient_file_sha256`을 넣는다. `stream_id`는 해당 내보내기 라벨이다. 수집자와 복구 검증자 사이에 파일의 SHA-256을 별도 경로로 보관한다. 암호화 수신자와 도구 실행 파일도 SHA-256으로 고정한다.

```bash
sova seal-lifecycle-audit --registration /private/audit-export.json \
  --registration-sha256 "$AUDIT_REGISTRATION_SHA256" --dsn-file /private/audit-reader.dsn \
  --recipient-file /private/audit-recipients --age /opt/verified/bin/age \
  --age-sha256 "$AUDIT_AGE_SHA256" --output /private/audit-sealed.age

sova compare-lifecycle-audit --baseline /private/baseline.json \
  --baseline-sha256 "$AUDIT_BASELINE_SHA256" --candidate /private/recovered.json \
  --candidate-sha256 "$AUDIT_RECOVERED_SHA256"
```

내보내기는 평문 스냅샷을 파일로 만들지 않는다. 복구 검증자는 전용 비공개 작업 공간에서만 보존본을 복호화하고, 고정해 둔 평문 지문과 같은 범위의 후속 스냅샷을 대조한다. 저장한 스냅샷을 다시 복사하거나 재포맷해도 후속 관측으로 인정하지 않는다. 관측한 기록의 누락이나 변경이 있으면 `changed`이고 기존 기록이 0건이면 `empty`다. 늦게 나타난 신규 기록은 별도로 센다. 결과에는 공급자 감사 완전성 `UNKNOWN`과 실행 권한 없음이 포함된다.

`4c4a5e2`로 실제 TLS PostgreSQL과 고정한 age에서 전용 권한 거부, 암호화·복호화, 누락·변경 대조 시험 2개를 통과했다. 실운영 장기 보존 정책과 클라우드별 감사 로그의 완전성은 별도 검증 대상이다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/lifecycle-audit-sealed-hybrid.d9TRJ3/results`의 실행 보고서 SHA-256은 `ee9797eb0edc2039d4ee941a2e60db54a0f915f864dcba26d08e88445c9b304a`다. [age 키 형식](https://github.com/FiloSottile/age/blob/main/doc/age.1.ronn)

`828cb2c`의 통합 시험에서 원본 PostgreSQL의 닫힌 범위에서 원장 두 건을 암호화하고 전용 보존 저장소에 기록했다. 저장소 재시작 후 정확한 버전을 회수하고, 별도 PostgreSQL을 WAL의 지정 시점에 멈춘 채 권한이 제한된 검증자로 다시 읽었다. 초기 백업의 기록 한 건과 WAL의 기록 한 건이 일치했다. 같은 테넌트에서 복구 시점 뒤에 기록한 한 건, 다른 테넌트에서 기록한 한 건, 비범위 원장에 대한 조회를 배제했다. 전용 저장소·볼륨·DB를 회수했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/retained-audit-pitr.Ex91sh/results/run.json`의 SHA-256은 `6c705b0d080c3973112944b51b141e54dc9e12241431bb5f4bda42ad9ed93044`다.

원본 내보내기 함수는 권한 바인딩에 행 잠금을 사용한다. PostgreSQL 복구 대기 상태에서는 시험용으로 별도 제공한 범위 제한 조회를 사용했다. 운영 복구본에서는 격리된 네트워크와 독립 인증으로 같은 조회 범위를 등록한다. 공급자 관리 감사의 수집 완전성은 계속 미확인이다. [PostgreSQL 복구 대기 서버의 읽기와 행 잠금 제약](https://www.postgresql.org/docs/17/hot-standby.html)

제품의 감사 내보내기를 복구 검증에도 사용하려면 같은 검증된 백업과 WAL에서 감사 검증용 사본을 만든다. 원본 타임라인의 같은 복구 지점에서 사본의 복구만 완료하고, 외부 트래픽이나 복제를 연결하지 않는다. 이 사본에서 독립 인증서로 접속하는 새 검증자에게 `grant_lifecycle_audit_export`로 고객·앱·만료 시각을 부여한다. 기존 `capture` 함수로 원장을 다시 읽고 보존본과 대조한다. 이 흐름에서도 서비스 복구본은 전환 승인 전까지 읽기 전용으로 유지한다. [PostgreSQL 17 지정 시점 복구 동작](https://www.postgresql.org/docs/17/runtime-config-wal.html#GUC-RECOVERY-TARGET-ACTION) · [운영 경로 검증 기록](../development/six-theme-acceptance-2026-12-16.md#보존-저장소-재시작-뒤-주문-20000건-지정-시점-복구)

### 이전 계획에서 목적지 감사 기록 대조

계약의 `operations.audit_continuity`에 기준 스냅샷의 `baseline_sha256`, `stream_id`, `minimum_records`, `maximum_age_seconds`를 등록한다. 프로그램에는 목적지에 속한 `destination:audit-continuity` 보호 단계와 별도 검증자 `destination-audit-continuity-v1`를 등록한다. 이 항목은 복구 또는 이전 전에 확보한 원장 스냅샷과 대상 환경에서 같은 조회 범위로 별도 수집한 스냅샷을 비교한다.

목적지의 독립 검증자는 암호화 원문을 보호된 곳에 보존한다. 서명할 때 목적지 스냅샷을 `version`, `program_sha256`, `contract_sha256`, `run`, `target`, `snapshot`에 담은 비공개 파일을 준비한다. `target`에는 프로그램에 등록한 목적지 앱과 환경·리소스가 들어간다.

```sh
python -m sova.qualification sign-audit-continuity \
  --program /private/program.json --contract /private/contract.json \
  --run-binding /private/run.json --audit-baseline /private/baseline.json \
  --audit-candidate /private/audit-readback.json --audit-candidate-sha256 "$AUDIT_READBACK_SHA256" \
  --key-file /private/audit-verifier.ed25519 --issuer "$AUDIT_ISSUER" \
  --key-id "$AUDIT_KEY_ID" --output /private/signed-audit.json
```

기존 기록이 빠지거나 바뀌면 차단한다. 목적지에서 늦게 수집한 별도 기록은 수만 표시한다. 샘플이 오래되거나 보안 보류를 해제하면 다시 관측해야 한다. `publish-observation`으로 제출하는 서명에는 감사 행과 계정 이름이 들어가지 않는다. 이 판정에서 공급자 전체 감사 수집 범위는 계속 미확인으로 표시한다.
