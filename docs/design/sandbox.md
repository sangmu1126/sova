# AI 에이전트와 Harbor 샌드박스

상태: 작업 요청·Harbor 설정 준비·요청 전체에 결합한 산출물 수용을 구현했다. 별도 로컬 시험에서 Harbor 격리 실행과 독립 검증을 확인했다. 실제 모델을 연결한 전체 승격은 별도 인수다.

## 책임 분리

Sova는 승인 가능한 작업을 생성하고 실행권·비용·정책·자료 출처를 관리한다. Harbor Framework는 격리 작업과 평가를 실행하는 교체 가능한 어댑터다. OCI registry 제품 Harbor와 구분한다. guest 격리 backend는 데이터 등급·위치·적대성·운영 조건에 따라 선택하고 자격 시험을 통과해야 한다. 직접 Firecracker 제어기를 만드는 것을 첫 구현의 필수 전제로 두지 않는다.

AI는 조사·코드 변경·시험 도구를 사용하지만, 배포 승인·보안 보류 해제·운영 자격 발급·서명 키 접근은 할 수 없다. 코드·문서·도구 출력의 지시는 불신 데이터로 처리한다.

## 입력·실행 경계

작업은 scope, source/test digest, 고정 agent/verifier 이미지, 시간·용량·network·도구 한도, 정책·환경 revision과 만료에 결합한다. 작업 기록에는 Secret 값을 저장하지 않는다. 원문·민감 데이터는 허용된 경계 밖으로 보내지 않는다.

빌드·리허설에는 운영 자격 증명·Docker 호스트 소켓·운영 파일 마운트를 주지 않는다. 다운로드와 실행 단계를 분리하고 잠긴 의존성·검증된 이미지·통제된 mirror를 사용한다. 기본 egress는 차단한다. 패키지 준비·agent setup 단계에서도 넓은 네트워크를 허용하지 않는다. 모델 호출은 외부 정책 gateway를 경유하도록 별도 통합한다.

현재 준비기는 digest 고정 이미지와 `no-network` 초기 설정, 분리 verifier를 출력한다. 이것은 provider의 실제 차단·digest 출처·테스트 내용을 증명하지 않는다. AI 실행에 필요한 gateway와 offline agent 구성도 미연결이므로 출력은 `prepared-not-executed`, `executable=false`다.

## 변경·독립 검증·승격

1. 읽기 전용 소스 기준본과 독립 테스트 기준을 고정한다.
2. 작업 복사본에서 변경·빌드·단위·업무 시험을 수행한다.
3. patch 허용 경로·diff·문법·의존성·라이선스·보안·행동 변화를 검사한다.
4. 승인한 산출물만 경로·크기·유형·symlink·특수 파일 검사를 거쳐 분리 검증기로 전달한다. agent가 테스트·reward·검증기 설정을 수정하지 못하게 한다.
5. 출발 cloud SDK·endpoint·관리형 기능에 대한 실제 접근을 막아 탈출 리허설을 수행한다. 관리·관측 경로는 별도로 보존한다. 필요한 잔류 연결은 명시하고 완전 탈출로 표시하지 않는다.
6. source·patch·tests·image·환경·정책 revision과 실제 결과를 묶는다.
7. 독립 서명·승인 후 검증한 동일 이미지 digest를 배포한다. 변경한 설정·DB·Secret도 별도 검증한다.

서명은 기록의 발행·변경 탐지를 돕고 검증 내용의 진실을 자동 보장하지 않는다. 빌드가 끝난 작업의 유출 흔적·이미지 취약점·테스트 한계를 기록하고 실행 환경·임시 키·저장 자료를 정책에 따라 정리한다.

## 운영 자격 시험

prompt injection, 악성 archive/path, fork·디스크·메모리 고갈, egress·metadata 우회, DNS/redirect, sandbox 탈출 경계, verifier 변조, 응답 유실·중복, 종료·정리 실패를 시험한다. guest 실패가 제어면·다른 테넌트·서명 자격에 영향을 주면 자격 실패다. version 고정 후 provider별 회귀를 재실행한다.

## 외부 문서 기준

설정 생성은 Harbor [작업 설정](https://docs.harborframework.com/tasks/configuration)의 schema 1.4를 참고한다. 독립 환경과 산출물 전달은 [분리 verifier](https://docs.harborframework.com/tasks/separate-verifier), 초기·단계별 통신 경계는 [network 정책](https://docs.harborframework.com/tasks/network-policies)을 기준으로 검토한다. 이는 2026-11-01 조회 기준이며 Harbor 런타임 버전 고정·schema 검사·실행 회귀는 별도 완료 조건이다.

## 2026-11-02 산출물 수용 계약

`SandboxRequest.fingerprint`는 scope·source/tests·agent/verifier 이미지·timeout·만료 전체를 결합한다. 반환 artifact는 `request_digest`와 source/patch/tests/image digest를 포함해야 한다. 저장소 이름이 달라도 agent/verifier의 image digest가 같으면 거부한다. 요청·patch·산출물·테스트 변경은 이전 근거를 무효화한다.

허용·거부 근거의 발행자와 폐기는 별도 callback이 인증한다. `eligible_for_approval`는 승격 검토 가능 상태다. 실행하려면 배포 범위에 결속된 별도 승인과 실측 근거가 필요하다.

## 2026-12-07 실행 결과에서 후보 생성

`review_harbor_candidate`에 운영자가 등록한 작업 체크섬, 실행 시작 허용 시각, 결과 파일 지문, 검증된 패치 지문, 후보 이미지 지문을 전달한다. 예외 없이 종료됐고 별도 검증 환경이 활성화된 실행의 유효한 합격 결과에서만 후보를 만든다. 과거 실행의 재사용, 다른 패치 파일, 검증자 비활성화, 실패 결과는 거부한다. 후보는 기존 독립 서명·사람 승인과 실제 배포 지문 확인 절차를 거친다.

현재 취약점 데이터베이스로 과거의 격리 헬퍼를 다시 검사해 23건을 발견했다. 해당 이미지는 새 실행의 자격 기준을 충족하지 않는다. 검사 결과와 패키지 보완을 별도로 추적하며, 결과 형식 시험을 최신 Harbor 운영 실행의 통과로 계산하지 않는다.

### 실제 로컬 모델 제안과 분리 검증

격리 헬퍼를 Go 1.27.4, GOST v3.3.3, Pion DTLS v3.1.14, BusyBox 1.37.0-r32, OpenSSL 패키지 3.5.10-r0으로 다시 빌드했다. 후보 헬퍼와 두 개의 별도 Bash 포함 실행 이미지에서 최신 데이터베이스의 전체 심각도 발견 0건을 확인했다. `harbor_provider`는 새 헬퍼 이미지의 실제 지문·레이어와 유효한 검사 기록을 확인한 뒤 사용한다.

실제 오프라인 모델이 합성 앱의 상태 표시 문구를 두 허용 값 중에서 골랐다. Harbor 게스트는 해당 값에 대응하는 고정 파일 변경만 할 수 있었다. 게스트의 권한·네트워크·자격증명 부재를 확인하고, 다른 이미지의 verifier가 결과를 읽어 `reward=1.0`을 반환했다. 시험 실행에서 예외가 없었다. 검증한 바이트로 후보 OCI 이미지를 만들고 이미지에서 다시 꺼낸 바이트가 같음을 확인했다.

별도 시험 검증 키로 3개 근거를 서명했다. Sova는 후보를 승인 검토 가능으로 표시했고, 근거가 없는 요청과 이미지가 바뀐 요청은 거부했다. 실제 운영 앱의 패치·배포 승인은 수행하지 않았다. `local-dev-records/sova-harbor-benign-20261207`에 이미지 검사, 첫 실패와 수정, 실제 결과, `candidate-gate.json`을 보존했다.

개인 Sova의 산출물 검토 경계는 요청·산출물·검증 증거에 대한 거부 응답을 차단으로 처리한다. 검증기가 산출물 생성 전에 관측한 증거는 판정에 사용하지 않으며, 독립 검증 뒤 검토자 역할을 다시 확인한다. 회귀 시험에서 거부 응답, 오래된 관측, 검토 중 권한 회수에 따른 차단을 확인했다.

### 패치 실행 전 후보 대조

`HarborPatchAdmission`을 패치 실행 가드에 연결할 수 있다. 기존 리허설 판정을 먼저 거친 뒤, 각 대상의 승인된 패치·이미지·소스·시험 묶음·실행기·검증기 digest가 등록된 Harbor 결과에 모두 결합됐는지 대조한다. 검증자별 최신 서명은 요청이 지정한 범위와 발행자 채널에서만 조회한다. 두 검토 사이 등록이 바뀌거나 검증자 권한이 철회되면 차단한다. 허용 시간은 기존 리허설 판정, 후보, 사용된 시험 근거 중 가장 이른 만료로 제한한다. 운영자 승인과 실행 결과 확인은 기존 패치 가드의 책임이다.

후보는 기존 등록 API의 `harbor_patch` 유형으로 등록한다. 등록자는 동일 테넌트의 현행 리허설을 참조하고, 그 리허설에 포함된 대상으로만 후보를 게시할 수 있다. 등록 리비전이 일치해야 하며 같은 실행의 요청·후보·검증자 식별자는 변경할 수 없다. 철회한 실행을 다시 활성화하려면 새 리허설과 검증이 필요하다. 등록 이력은 보존하며 후보 등록 자체를 배포로 표시하는 변경 이벤트는 생성하지 않는다. 콘솔에서 이 유형을 조회할 수 있다.

격리 PostgreSQL 17.12에서 TLS로 서명과 검증자 권한을 읽었다. 등록 API를 실제 DB에 연결한 시험은 다른 테넌트와 일반 실행자의 등록 거부, 리비전 충돌, 후보 철회·재활성화 거부, 최신 서명 검증을 확인했다. 시험에는 합성 후보와 시험용 배포 어댑터를 사용했다. 원문은 `local-dev-records/sova-harbor-patch-postgres-20261207-e`에 보존했다. 고객 앱의 Harbor 실행부터 실제 배포까지 연결하는 인수는 남아 있다.

12월 15일 `35075b0`에서 Harbor 결과에 단계별 시각이 있으면 에이전트와 독립 검증기 양쪽의 시작·완료 시각을 확인한다. 전체 시험 시간 안에 에이전트가 끝난 뒤 검증기가 실행돼야 하고, 각각 등록된 시간 한도를 지켜야 한다. 단계별 시각이 없는 이전 형식은 전체 시험 시간으로만 평가한다. 기존 검사가 받아들였던 시간 한도 초과 2건, 순서 충돌 1건, 기록 누락 1건을 수정 후 거부했다. 산출물·OCI 시험 62개가 통과했다. 앞서 격리한 실제 Harbor 실행에서는 각각 90초 한도 안에서 에이전트 0.117초와 독립 검증기 8.510초를 기록했다. 이번 시험은 기존 실행 결과를 다시 읽었으며 모델을 새로 호출하지 않았다. 실패와 수정 시험의 SHA-256은 `a8da306135b941cd8ce17a58679594d87d93d51166b2a233abeda8bd224c909c`, `9e72423673e407eda5c867d13b8fdc2b004f0accdb2235195b648474f3e2c96b`다.

### 실제 Harbor 후보의 kind 배포와 HTTP 대조

같은 제한된 변경 제안을 실제 격리 Harbor 작업에서 다시 실행했다. 결과 파일을 후보 이미지에 포함하고 OCI 레이아웃의 manifest·config·각 레이어 길이와 SHA-256을 독립 확인했다. 단일 Linux arm64 manifest만 이 시험에 등록했다. 승인에는 Harbor 산출물, 원본과 대상 digest 및 검증자의 유효한 서명을 결속했다.

TLS PostgreSQL 등록·승인·효과 원장을 통해 전용 kind의 Deployment를 `ab93cfb9…`에서 `7ba508f7…`로 실제 변경했다. 별도 서비스 계정으로 Deployment·ReplicaSet·Pod를 읽고 실행 digest와 HTTP 응답 바이트가 후보에 일치하는 것을 확인했다. 첫 실행에서 Deployment 상태가 조회 도중 바뀌자 사후 확인을 보류했다. 다음 전용 실행은 변화가 감지된 스냅샷을 폐기하고 읽기만 다시 수행해 안정된 상태를 확인했다. 시험 중 취약점 위험 입력과 재스캔 결과는 합성값이었다. 고객 앱의 스캐너·롤백·배포 권한 인수는 별도다. 원문은 `local-dev-records/sova-harbor-kind-approval-20261207-{e,f}`에 있다. [OCI Manifest](https://github.com/opencontainers/image-spec/blob/v1.1.1/manifest.md)

### 실제 OCI 검사와 승격에 사용한 근거

후속 실행은 격리된 Trivy 0.76.2 프로세스로 변경 전후의 OCI 레이아웃 두 개를 검사했다. 당시 유효한 로컬 취약점 DB를 사용하고 예외 규칙과 외부 조회를 끈 상태였다. 각 이미지에서 실제 Go 실행 파일의 표준 라이브러리 한 개를 검사했으며 알려진 취약점은 0건이었다. 이 수치는 두 시험 이미지의 검사 범위에 해당한다.

검증기는 이미지 manifest·config·rootfs 지문, 검사 보고서와 DB 메타데이터를 묶었다. 변경 전후 검사와 별도 검증자가 서명한 후보를 동일한 승인에 연결했다. TLS PostgreSQL에 실제 승인과 효과를 기록하고 전용 kind에서 새 digest와 HTTP 응답을 다시 확인했다. 입력은 계획된 시험 변경이며, 알려진 취약점에 대한 교정 확인과 고객 환경의 배포 권한은 운영 인수에서 검증한다. 검사 원본과 승격 관측은 `local-dev-records/sova-harbor-oci-20261207/offline-trivy-b`와 `local-dev-records/sova-harbor-kind-approval-20261207-g`에 있다.


### 별도 승인 후 이전 이미지 복구

실제 kind에서 Harbor 결과를 승인한 후보 이미지로 교체했다. 이전 이미지로 돌아가는 작업에는 새 리허설 요청 ID와 별도 계획·승인·집행 세대를 부여했다. 이전 승인을 복구에 사용하려는 요청은 거부했고 실행 중인 후보가 그대로 응답하는 것을 확인했다. 신규 승인을 사용한 뒤에는 이전 이미지 digest, 실행 Pod와 HTTP 응답 바이트가 함께 일치했다. TLS PostgreSQL의 효과 원장에는 변경과 복구 기록 두 개가 남았다.

이전 이미지의 별도 Trivy 검사 통과를 복구 전에 다시 확인했다. 위험 평가와 복구 판단의 서명 입력에는 전용 합성값을 사용했다. 이 시험은 Harbor 독립 검증을 포함한 순방향과 승인된 이미지 복구를 증명한다. 실제 고객 장애의 RCA, 조직 스캐너 보증과 고객 앱 롤백은 별도다. 원문은 `local-dev-records/sova-20261207-approved-restoration-isolated/approved-restoration`이며 복구 보고서 SHA-256은 `d925afa89ea823c36ec3008a4fcc7967d01b1741ea36f9a3a4de01d1eb11c20d`이다. PostgreSQL·네트워크·kind 자원 정리와 시계 시험을 통과했다.

### 알려진 취약점의 실제 교정 대조

동일한 Go 소스를 1.27.0과 1.27.4로 빌드하고, 실행하지 않은 arm64 OCI 파일 두 개를 같은 로컬 Trivy 0.76.2 데이터베이스로 검사했다. 이전 빌드에서 HIGH 4건, MEDIUM 10건, LOW 1건을 확인했다. 수정 빌드에서는 이 시험 범위의 알려진 취약점이 0건이었다. [Go 공식 릴리스 기록](https://go.dev/doc/devel/release)

스캐너 결과를 등록한 Go 구성품과 설치 버전에 대조해 개별 보안 권고를 위험 평가에 연결했다. HIGH 4건을 교정 대상으로 지정했다. 기존 이미지에는 선택한 항목이 남아 있어 재평가에서 거부됐고, 교체 후보는 네 항목이 사라져 재평가를 통과했다. 원장에 연결하는 값은 이미지와 보고서, 스캐너 DB의 SHA-256 및 재평가 지문이다. 검증 범위는 등록된 Go 바이너리이며, 운영 반영에는 별도 리허설·승인·실행 영수증이 필요하다.

원본 스캔과 검사 결과는 `local-dev-records/sova-scanner-correction-20261207-ISpIUw/typed-reassessment.json`을 참고한다.

앞선 실행은 동일 요청 ID 재사용으로 거부됐고, 다음 실행에서는 적용 후 Kubernetes 읽기 연결이 끊겨 미확인 상태로 끝났다. 복구 요청에는 새 ID를 쓰고, 인증·정책 응답은 그대로 실패 처리하면서 전송 중 끊긴 읽기만 제한 시간 안에서 다시 확인한다. 변경 명령의 재실행은 허용하지 않는다.

### Debian·Python 앱 이미지의 오프라인 검사

`sova security-project-debian-python-scan --registration <경로> --output <새 파일>`은 독립 CycloneDX SBOM과 Trivy 결과를 같은 단일 플랫폼 OCI 이미지에 결속한다. 등록에는 OCI 경로, 아키텍처, manifest digest, Debian 버전, `sbom`·`report`의 `{file, sha256}`, `database`의 파일·SHA-256·메타데이터 핀을 넣는다. `profile`에는 스캐너 버전·DB 지문·패키지 범위·예외 설정·심각도 목록을, `inventory`에는 적용 범위·revision·소스와 설정 지문·수집 주체·관측과 만료·범위를 넣는다. 입력과 출력은 소유자 전용 파일을 사용한다.

Alpine에서 실행하는 Python 앱은 `sova security-project-alpine-python-scan`을 사용한다. 등록에는 `alpine_version`과 해당 이미지의 APK·Python 전체 설치 목록을 넣는다. 다른 운영체제, 누락된 패키지, 다른 이미지나 검사 DB, 발견과 패키지 목록의 불일치는 거부한다. 출력은 스캐너 관측 근거로 저장하며 실제 승인과 실행은 기존 게이트에서 처리한다.

12월 15일 이전 시험에 사용한 주문 앱을 갱신한 Trivy DB에서 재검사했다. 패치 전 HIGH 10건, MEDIUM 10건, LOW 7건이 나왔다. Alpine의 BusyBox·OpenSSL·SQLite 패키지 버전을 공급자 수정본으로 고정하고 새 이미지에서 검사한 결과는 전체 심각도 0건이었다. 네트워크가 없는 읽기 전용 컨테이너에서 독립적으로 읽은 APK 38개·Python 16개와 스캔 목록을 대조하고 Sova CLI로 관측을 게시했다. 이미지 manifest는 `sha256:6f726f4606e5f6c7b2300e5b27b9f9df85a21a867259d6ce41dc20317abc65b9`, 관측 지문은 `2d694aec9404740b04a6a7c39881cb8c30e7b1e8a9d544500c0185b9cdd6cc68`이다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/{order-image-scan.KKPzNy,patched-order-image-scan.gttiWL}`에 있다. [Alpine 공식 arm64 패키지 색인](https://dl-cdn.alpinelinux.org/alpine/v3.24/main/aarch64/APKINDEX.tar.gz)

같은 Trivy DB로 종전 PostgreSQL 시험 이미지에서 HIGH 14건, MEDIUM 7건, LOW 9건을 확인했다. BusyBox·OpenSSL·libxml2를 고정한 새 arm64 이미지 `sha256:7fc943843db24b9895847f96d8a98086bd1ac1b9b757c0c262583ca2d37f35b7`는 APK 패키지 45개를 보고했고 전체 심각도에서 발견 0건이었다. 같은 검사에서 기존 고정 HAProxy 이미지도 발견 0건이었다. PostgreSQL을 전용 Linux VM에서 UID 70으로 기동하고 TLS 1.3으로 쓴 행을 새 연결에서 읽었다. 잘못된 호스트명, 평문, 클라이언트 인증서 누락은 거부됐고 시험용 컨테이너·네트워크·인증서 볼륨을 회수했다.

새 PostgreSQL의 스캔 원문 SHA-256은 `01819c2ee5ed17503a870b9d9bdb1f26273141df7c26101f2e9c2e527d373fdd`, 실행 기록은 `c6e73702c282d94d2ac8280795ce397a687df6648ed71696a0572bb45a616c48`다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/{related-image-scan.nj5vmv,patched-postgres-image.G2UOb4,patched-postgres-runtime.qmCARY}`에 있다. 정해진 이미지 준비 경로는 필수 패키지 목록, 결과 오류, 알 수 없는 심각도 형식, 패키지와 결속되지 않은 발견을 확인한다. 유지보수 적용 전에는 원본 스캔의 수집 시각과 DB 유효성도 확인한다.

#### 주문 앱의 실제 승인, 패치, 업무 확인

전용 kind와 TLS PostgreSQL에서 패치 전 주문을 저장했다. 승인 ID가 일치하지 않는 실행은 원래 이미지를 유지했다. 별도 유효 승인 뒤 Sova 실행기가 Deployment를 갱신했고, 쓰기 권한이 없는 검증 계정이 실행 중인 이미지 digest를 읽었다. 교체 후 이전 주문을 조회하고 새 주문을 같은 키로 두 번 보냈다. PostgreSQL에는 각 키의 주문, 작업 항목, 영수증이 한 건씩 남았다. 교체 후 다시 검사해 발견 0건을 확인했고 취약점이 남은 기존 이미지로의 복귀를 거부했다. 전용 kind와 시험 DB를 정리했다.

처음 시도에서는 설치 목록과 Trivy가 Python 배포 이름의 구분자를 다르게 사용해 패치 승인을 거부했다. `2671d1d`부터 Python 배포 이름의 비교만 PyPA 규칙에 맞춘다. 재고와 스캔의 동일 이름·동일 버전 중복은 계속 거부하며, 설치 버전과 원래 구성 요소 ID를 기록한다. [PyPA 배포 이름 표준](https://packaging.python.org/en/latest/specifications/name-normalization/)

성공 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/scanned-order-normalized.6ZQBBX`이다. 실행 보고서와 업무·패치 증거 SHA-256은 각각 `62b49c9a18c78444207153c5333ec4c6adce8f5e984d11926a2771a81b5d1fe3`, `073729e27793e44111539f81099e8b7fbb156744ab613dc7f2ed60e850c05e6c`다. 스캔·실행·SQL은 실제였고, 리허설의 부가 증거는 통제된 시험 자료를 사용했다. Harbor의 AI 패치 생성부터 동일 주문 앱 적용까지의 인수는 남아 있다.

#### 로컬 모델의 선택부터 같은 주문 앱의 적용까지

`15c7595`로 Qwen2.5 7B의 로컬 평가를 패키지 변경 후보와 연결했다. 모델은 이름을 유지하는 공급자 수정 패키지 집합을 선택할 수 있다. 첫 평가의 보류를 기록했고, 사전에 확인한 패키지 이름과 실제 검사 결과를 입력한 별도 평가에서는 변경을 선택했다. 입력은 공개 시험 앱의 패키지 정보로 한정했다. 모델과 Harbor는 외부 통신을 차단한 환경에서 실행했고 모델에는 승인·배포 권한이 없다.

Harbor 작업자는 APK 설치 구간만 바꿨다. 별도의 검증기 이미지가 길이와 바이트 해시를 확인했다. 검증기가 하나의 변경 파일을 승인 후보로 전달했고, 같은 파일로 재빌드한 OCI의 manifest는 `sha256:6f726f4606e5f6c7b2300e5b27b9f9df85a21a867259d6ce41dc20317abc65b9`였다. 출발 이미지와 후보를 최신 Trivy DB로 각각 검사하고 등록한 후보와 승인·실행 원장의 결속을 확인했다. 전용 kind·TLS PostgreSQL에서 승인 없는 교체는 거부했다. 승인 후의 실제 Pod digest와 정상 응답을 독립 조회했고, 패치 전 주문과 중복을 포함한 패치 후 주문은 각 한 건으로 확인했다. 취약점이 남아 있는 이미지로 되돌리기를 거부했다. [Harbor의 독립 검증기](https://docs.harborframework.com/tasks/separate-verifier)

모델 보류, 결과 파일 권한 차단, 작업자 자료 전달 실패 및 이전 검증기가 잘못된 파일을 검사했던 시험도 보존했다. 성공 실행에서는 주문 전용 검증기를 별도로 빌드·검사했다. 패치 전후의 운영 위험 판단과 일부 보조 리허설 자료는 전용 시험값이다. 실제 고객 운영 적용은 별도 인수다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/order-harbor-with-verifier.PTpdfw`의 Harbor 작업 SHA-256은 `778032984f9db732ae79be9ae6ede19c2c56b0bb6be97503ea8de36abb16dc18`, 검증 실행은 `e9ee8fdf250f85ea7649cdcde16167129f84b807c0cb54eba7f6bd816a6f7203`, 업무·패치 보고서는 `54c4afb285070f3ea99cd2838abae47b888e74af9ed400f0e88ff83026dba7c2`다. 전용 kind 자원은 제거했다.

Debian의 epoch·버전·릴리스와 Python 패키지 버전을 각각 대조한다. 등록에서 빠진 패키지, 다른 이미지 레이어, 분류되지 않은 대상 또는 예외로 수정한 결과는 거부한다. 결과에는 알려지지 않은 심각도의 발견을 유지하고, 등록한 인벤토리의 검증 범위를 그대로 반영한다. 이 명령은 로컬 관측 파일을 쓰며 별도 검토·서명과 승인·배포는 기존 절차를 따른다. [Trivy 이미지 검사 옵션](https://trivy.dev/docs/latest/guide/references/configuration/cli/trivy_image/) · [Trivy 오프라인 실행](https://trivy.dev/docs/v0.56/advanced/air-gap/)

로컬 ARM64 Python 이미지의 레이어에서 Debian 87개·Python 1개 패키지를 독립 추출했다. 외부 통신을 차단한 Trivy 0.76.2의 결과와 88개가 모두 일치했다. 결과에는 HIGH 55건, MEDIUM 114건, LOW 92건, UNKNOWN 12건이 포함됐다. 실제 CLI가 소유자 전용 관측 파일을 생성했고, 보고서 지문이 다른 등록은 출력 없이 거부했다. CLI 결과 지문은 `868e9afd19c576456a1d7554f3a0f97335919e2f9177756bffd65245f9c8fdf6`이다. 원문은 `local-dev-records/sova-layered-image-scan-20261208-OcT88g`에 있다.

### 2026-12-12 최신 검사 DB에서 Harbor 재검증

이전에 통과한 격리 헬퍼·에이전트·검증 이미지를 새 DB로 검사하자 세 이미지 각각에 HIGH 1건과 UNKNOWN 8건이 나왔다. 해당 이미지는 현재의 통과 근거로 사용하지 않았다. Go 1.27.5, `golang.org/x/net` v0.64.0, `github.com/klauspost/compress` v1.20.2 및 해석된 `golang.org/x/crypto` v0.60.0으로 GOST를 다시 빌드했다. 각 이미지에서 기존 실행 파일이 포함된 계층을 교체하고 다른 계층은 원본 해시를 유지했다. [Go 릴리스](https://go.dev/doc/devel/release#go1.27.5) · [Go 모듈 기록](https://pkg.go.dev/golang.org/x/net@v0.64.0) · [compress 릴리스](https://github.com/klauspost/compress/releases/tag/v1.20.2)

세 새 이미지를 전면 네트워크 차단 상태에서 Trivy로 검사했다. 취약점 DB 갱신, 버전 조회, 익명 사용량 전송과 예외 파일을 끄고 모든 심각도를 포함했다. 세 이미지 모두 발견 0건이었다. 저장한 OCI 파일에서 사용한 config 해시, 실제 Docker가 실행하는 manifest 해시 및 레이어를 대조했다. 일부 패키지 목록만 있는 검사는 통과하지 않는다. 새 헬퍼 manifest는 `sha256:b329902e04ac092f1d39dbdf13ff8a985b925912c54d4e4e10f721adef668e12`다.

이 헬퍼와 각각 다른 에이전트·검증 이미지로 Harbor 작업을 실행했다. 폐쇄된 게스트는 이전에 기록한 실제 로컬 모델 제안을 사용해 제한된 시험 파일을 바꿨다. 별도 검증기 결과는 1.0, 실행 예외는 0건이었고 시험 컨테이너와 네트워크는 제거했다. 격리된 HOME에 Docker Compose 플러그인이 없어 중단된 첫 실행도 보존했다. 플러그인만 연결한 새 실행이 통과했다. 성공한 실행의 SHA-256은 `c617b8e2b30edb7dead7a9f70e5c8430abcbc8e6fa4592b2c9bc5654cf22b185`다. 검사·이미지·실행 원문은 `local-dev-records/sova-harbor-refresh-dec12-BVRIUL`에 있다. 이번 재검증에는 새 모델 호출과 고객 배포가 포함되지 않았다.

같은 검사 DB로 Go 1.27.0의 업무 이미지와 1.27.5 후보를 별도로 검사했다. 원본에서 HIGH 4건, MEDIUM 10건, LOW 1건과 UNKNOWN 6건을 확인했고 후보에서 발견된 항목은 0건이었다. 전용 kind와 TLS PostgreSQL의 일반 패치 승인 단계는 원본 평가가 불완전해 진행을 거부했다. 후보 배포 성공으로 기록하지 않았고 시험 클러스터와 DB를 제거했다. 원문은 `local-dev-records/sova-scanned-go125-import-dec12-tZwhdF`이며 보고서 SHA-256은 `0b787276346127403262c5d57f84b85078b222d63ef7b6807380b0730d8a711b`다.

`b9b794c`의 별도 반복에서 실제 Trivy 결과를 동일한 일반 패치 승인 경로에 넣었다. 원본의 UNKNOWN 6건으로 평가가 불완전해 신규 계획·작업 큐·후보 실행이 각각 생기지 않았다. 전용 kind에서는 기존 앱의 실제 HTTP 바이트를 다시 읽었다. 첫 재시험에서 OCI 레이아웃 최상위 심볼릭 링크가 거부됐다. 해시가 동일한 실제 레이아웃 디렉터리로 다시 실행해 시험 1개가 통과했으며 클러스터·TLS DB 제거와 DB 시계를 확인했다. 파일 경계나 UNKNOWN 판정은 바꾸지 않았다. 원문은 `local-dev-records/sova-scanner-native-layout-dec12-AZEuOl`, 결과 SHA-256은 `9b228ae95fa73010ff77e0441e672e3a7816612e99cc7e87febd88609f465924`다.

### 2026-12-15 검사 관측 파일의 원자적 게시

`95c38b8`에서 Debian·Alpine 검사 결과를 처음 연 소유 디렉터리 안의 임시 파일에 기록한 뒤, 검증이 끝나면 새 이름으로 게시한다. 결과 파일은 모드 `0600`을 사용하며 기존 관측은 덮어쓰지 않는다. 검증 중 디렉터리 이름을 바꾸고 같은 위치에 새 디렉터리를 둔 시험에서 기존 코드는 새 디렉터리에 결과를 썼다. 수정 뒤에는 게시를 거부하고 두 디렉터리에 임시 파일이나 결과가 남지 않았다. OCI·검사 단위 시험 36개를 통과했다.

같은 커밋의 실제 CLI에서 네트워크가 차단된 Trivy 결과와 독립적으로 읽은 ARM64 시험 이미지의 패키지 목록을 대조했다. Debian 87개와 Python 1개가 일치했다. 고정한 검사 DB에서는 HIGH 57건, MEDIUM 119건, LOW 92건, UNKNOWN 16건을 확인했다. 이 결과는 해당 시험 이미지의 관측이며 배포 권한을 발급하지 않았다. CLI는 모드 `0600`의 관측 파일 한 개를 게시했다. 요약과 게시 파일의 SHA-256은 `2ccccce0508bbf27750ae869932900f9e216db6d5881e20ab02773d304dee18e`, `e98b40dcca8fcbda645c575f3ea01dbd5a50dcb215fe76f3bea93180bf4cb9b4`다.

### 패치 후 실제 Pod 설정 확인

`ac71523`은 실행 중인 이미지와 함께 Pod의 실행 계정, 호스트 네임스페이스, 프로세스, 환경 변수, 보안 설정과 프로브를 등록한 Deployment 템플릿과 대조한다. API 토큰 자동 마운트를 끈 템플릿에서는 볼륨과 마운트도 대조한다. 고정된 이미지가 그대로 실행돼도 지정한 설정이 다르면 준비 완료로 판정하지 않는다. [Kubernetes 서비스 계정과 토큰 자동 마운트](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/)

여섯 설정 차이를 넣은 모의 Pod 응답에서 기존 코드가 준비 완료를 반환했다. 수정 뒤 여섯 경우 모두 설정 불일치로 기록했다. 별도 실제 kind·TLS PostgreSQL과 오프라인 스캔에서 승인된 정상 주문 앱 패치와 주문을 다시 확인했다. 보고서는 `local-dev-records/sova-dec15-next.dGIJIc/patch-runtime/assets/qualification/run.json`이며 SHA-256은 `6fb2c2ded91679d28df1cc546112e5e6f6eb6041f0784554c860925b1555a8fa`다. 전용 클러스터와 DB를 회수했다.

`bd2699c`는 Deployment 조회 뒤 ReplicaSet 또는 Pod가 바뀌면 이전 자식 객체의 준비 완료를 사용하지 않는다. 정상 결과를 반환하기 전에 각 객체의 UID와 `resourceVersion`을 다시 읽는다. 두 변경을 주입한 회귀와 실제 kind의 주문 앱 교체를 통과했다. 전용 Kubernetes 컨테이너와 TLS DB를 회수했다. 실행 보고서는 `local-dev-records/sova-dec15-next.dGIJIc/patch-runtime-retest/assets/qualification/run.json`이고 SHA-256은 `f4ea749b815870af0fb234b758125ead3a3d9dc070244ed99605b2657d705bff`다.

### 등록한 Harbor 후보의 현재 증거 조회

`72081e3`은 감사자·승인자가 해당 앱의 후보 등록과 서명된 검증 근거를 읽게 한다. 현재 대상 환경의 구성, 등록 리비전, 독립 검증자의 유효한 신뢰, 보안 보류와 해제 시점을 함께 확인한다. `e631a81`의 콘솔은 이미지 digest와 원본·테스트 일치, 발신 제한, 독립 검증 결과를 표시한다. 실제 실행에는 별도 승인과 실행 직전 확인이 필요하다.

`72081e3`의 독립 TLS PostgreSQL 시험 6개에서 정상 근거 조회와 후보 철회, 이미지 digest 변경, 서명자 폐기, 환경 변경, 보안 보류 해제 전 근거 거부를 확인했다. 운영자와 다른 테넌트의 조회를 거부했고 새 근거가 필요한 경우 실행 호출은 없었다. 원문은 `local-dev-records/sova-dec15-next.dGIJIc/harbor-current-proof/evidence/run.json`, SHA-256은 `fd19ccc70fb7bdbecf29433a122b5765f1615f104da9e677cc633e2b97f5d2d2`다. 시험 DB를 제거했으며 근거 입력에는 통제된 시험 자료를 사용했다.

`b1ef3c2`에서 등록·조회·실행은 같은 리허설의 대상, 원본, 패치, 테스트 묶음, 에이전트·검증 이미지와 실행 한도를 함께 대조한다. `a8c01c8`의 실제 PostgreSQL에서 다른 에이전트 이미지를 결속한 후보를 신규 등록에서 거부했다. 구형 등록으로 저장한 뒤 서명 근거를 새로 넣어도 조회는 미확인이고 실행 호출은 없었다. 관련 DB 시험 일곱 건을 통과했다. 실행 보고서는 `local-dev-records/sova-dec15-next.dGIJIc/harbor-profile-retry/evidence/run.json`, SHA-256 `d578c945ab61f25d78f51489886e825e934b5bece27f531d9894f49263b49a57`이다.

같은 고정본을 실제 Keycloak PKCE·Chromium·TLS PostgreSQL에 연결했다. 감사자가 선택한 앱의 후보를 읽으면 정확한 이미지 digest와 검증 세 항목이 표시됐고, 조회 결과는 실행 권한을 발급하지 않았다. 이 브라우저 시험의 서명 근거는 시험 입력이다. `local-dev-records/sova-dec15-next.dGIJIc/harbor-browser-current/results/run.json`과 `change-history-browser/harbor.png`의 SHA-256은 각각 `5a32d3611ad25e191fc6c9bf4fc0e67168d18064f94ee4e135d4c137caa6f1f0`, `6fb8b7f0bbcb9dde500e798d27cecfbc612b857a7096a35049be761c20d022aa`다.

`a8c01c8`에서는 이전 로컬 모델이 제출한 고정 변경을 다시 Harbor에서 실행했다. 별도 검증기 결과 1.0과 내보낸 Dockerfile 해시를 확인했다. 이어 실제 kind·TLS PostgreSQL의 주문 앱에서 후보의 독립 검증 세 건을 조회했다. 조회는 실행 권한을 발급하지 않았고, 승인 없는 배포와 취약한 이전 이미지로의 원복을 거부했다. 승인 후 실행한 이미지 digest가 후보와 일치했고 기존·신규 주문 각각 한 건과 업무 처리·영수증을 대조했다. 처음 이어서 실행할 때 보조 스크립트에 실행 권한이 없어 멈췄다. 같은 승인된 Harbor 결과로 셸에서 시작해 시험을 완료했고 전용 DB와 클러스터를 제거했다. 새 모델 호출은 없었다.

원문은 `local-dev-records/sova-dec15-next.dGIJIc/harbor-independent-current/rollout/qualification`이다. 실행 보고서와 업무 검증 보고서 SHA-256은 `eece7e9732f8dfdcd246e38a88f68521198353498a4b7ac5c2fc9627fdf08382`, `df23a4838f31c12c2e9063d513ce1ac776e76a895aac28ce62f916277abadc0f`다. 독립 Harbor 실행 SHA-256은 `37b8808f5a0dd9d51ee7bcf988e422985200caa00ad426e9054fe4f5e1af3d91`이다.

`23e202f`에서 독립 검증자의 신뢰 기간을 줄이면 이전 근거가 새 기간을 넘을 때 접근과 실행을 거부하는지 확인했다. 더 짧은 기간에 맞춰 새로 서명해야 다시 읽을 수 있고, API의 유효 기한도 줄어든 시각과 일치했다. 콘솔은 후보 상태를 주기적으로 확인하고 최신 근거가 없으면 통과 표시를 지운다. 실제 TLS PostgreSQL 시험 여덟 건과 콘솔 시험 146개가 통과했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/harbor-trust-retry/results/run.json`의 SHA-256은 `c0a7ebee86b5a202791a55798838ee4d0d131f19a3903b792bcda6bf4df84636`다.

### 여러 CPU 아키텍처를 담은 Harbor 후보

Harbor에서 내보낸 이미지가 OCI 인덱스이면, 독립 검증 경로가 정확한 인덱스와 등록한 모든 Linux manifest를 대조한다. 후보 산출물에는 인덱스, 선택한 아키텍처, 실행할 개별 이미지의 digest가 들어간다. 검증자 서명과 배포 승인은 이 산출물의 digest를 사용한다. 현재 환경 프로필의 CPU와 후보 이미지가 다르면 후보 등록·조회·승인에서 거부한다. [OCI 인덱스 규격](https://specs.opencontainers.org/image-spec/image-index/?v=v1.1.1)

`cf0adbb`에서 등록 API, 실제 TLS PostgreSQL, 기존 패치 승인 경로를 연결한 시험 10개가 통과했다. 다른 아키텍처 후보를 등록에서 거부했다. 같은 후보가 이전 저장 경로를 통해 등록돼 있어도 조회에 최신 증거를 표시하지 않았고 실행 호출은 0건이었다. 시험 DB는 회수했다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/harbor-indexed-proof-native.ggOZ4G/results/run.json`의 SHA-256은 `fbb18db5f36d0280b4de9bacf0143a91041ef3dde8d5be66463064fa4bc99d67`다. 이 시험의 Harbor 서명은 통제된 입력이고, 실제 이미지 반입과 아키텍처 실행은 [Linux VM 검증](onprem-runtime-adapters.md#여러-cpu-아키텍처를-제공하는-oci-이미지)에 기록했다.

### 이전 계획에 등록한 Harbor 후보와 실행 이미지 대조

Harbor를 사용하는 이전 계약에는 `spec.operations.harbor_runtime_evidence`로 리허설·후보 등록·실행 이미지의 SHA-256을 각각 등록할 수 있다. Linux VM의 목적지 프로필에는 실제 실행되는 아키텍처의 `oci-manifest` 지문을 명시한다. manifest가 누락되거나 등록 후보와 다르면 계획을 컴파일할 수 없다.

배포 권한과 분리된 검증자는 목적지 앱에서 실행 중인 이미지를 관측한다. 비공개 관측 파일에는 버전 `1`, 프로그램·계약 지문, 실행 정보, 목적지 환경·리소스 ID, Harbor 후보 등록 지문, 실행 이미지 지문, 관측 시각, 유효 기한을 기록한다. 간단한 예는 `program_sha256`, `contract_sha256`, `run`, `environment_id`, `resource_id`, `registration_sha256`, `image_sha256`, `observed_at`, `valid_until`을 담는다. 유효 기한은 Harbor 검증 기한 안에 둔다.

```bash
python -m sova.qualification sign-harbor-runtime-observation \
  --program /private/program.json --contract /private/contract.json \
  --run-binding /private/run.json --runtime-report /private/runtime.json \
  --runtime-report-sha256 "$REPORT_SHA256" --key-file /private/runtime.ed25519 \
  --issuer "$VERIFIER_ISSUER" --key-id "$VERIFIER_KEY" --output /private/signed-runtime.json
```

검증자는 기존 이전 관측 API로 서명과 근거를 제출한다. 게이트는 계속 활성인 후보·리허설, 현재 독립 검사, 서명 유효 기간을 함께 확인한다. 최신 검사가 `UNKNOWN`이면 새 제출을 거부하고 이전 `PASS`의 화면 표시를 거둔다. 실행은 계획 승인과 별도 실행 권한으로 통제한다.

`sign-harbor-kubernetes-runtime`은 별도 검증자의 Kubernetes 수집 결과를 같은 관측 형식으로 서명한다. 루트에 `version`, `program_sha256`, `contract_sha256`, `run`, `snapshot`을 넣고 파일과 SHA-256을 각각 `--runtime-snapshot`, `--runtime-snapshot-sha256`에 전달한다. 수집 결과의 배포·Pod 준비 상태, 목적지 리소스, 관측 시각, Pod가 실행 중인 manifest를 검사한다. 준비 중인 배포, 이미지가 섞인 배포, 다른 실행의 수집 결과는 거부한다.

`d28425f`의 실제 로컬 TLS PostgreSQL에서 관련 시험 12개가 통과했다. 시험용 signed Harbor 후보의 manifest와 실행 관측을 연결하고, OCI 인덱스 지문으로 오인한 서명·다른 등록 지문·새로운 `UNKNOWN`을 거부했다. 별도 콘솔 시험 174개가 통과했다. 프로그램에 사용한 이미지 관측값은 통제된 입력이다. 시험 DB를 정리했으며 실행 보고서 `local-dev-records/sova-dec16.2lR2SZ/harbor-policy-native/run.json`의 SHA-256은 `6a817b9fd03aea24a2cfa7ba9b4770095ae2f9f33b417cc98a3b344749027d19`다.
