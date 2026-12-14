# 개인 환경 사용자 흐름 통합 — 2026-11-19

## 범위와 실행 기준

기준은 `5a6d625c719cd1cad18a5a4d779096181662ece3`이다. 기존 보안 보류의 읽기 전용 콘솔 연결 다음으로, 같은 앱·환경·계획을 선택해 등록부터 승인·실행·검증까지 연결한다.

사용자는 팀 개발 종료와 개인 AWS 전환을 지시했다. AWS는 개인 `default` 프로필의 계정 `265233844540`만 사용한다. 팀 SSO 로그인은 중단했다. 팀 저장소·공유 클러스터와 Sky는 변경하지 않는다. 개인 remote에 기능별로 커밋하고 검증 뒤 푸시한다. 다른 세션의 작업 트리는 수정하지 않는다.

## 완료 기준

| 순서 | 범위 | 완료를 인정할 근거 | 현재 상태 |
|---|---|---|---|
| 1 | 같은 앱·환경·계획 선택 | 메뉴 간 같은 서버 계획·digest를 유지하고 잘못된 범위를 거부 | 새 UI 로컬 E2E 통과. 운영 인벤토리 연결 별도 |
| 2 | 등록·계획·독립 승인·접수 | 실제 IdP 로그인, 작성자와 다른 승인자, 기존 API의 서버 권한 검사 | 실제 Keycloak 두 계정 PKCE·자기 승인 403 통과. 조직 SSO 인수 별도 |
| 3 | HTTP 앱·PG 사용자 흐름 | UI에서 접수한 같은 계획이 실제 HTTP·PG 효과와 연결 | 실제 로컬 API·폴링 프로세스·PG·HTTP 흐름 통과. 공유 파일 경로는 fixture |
| 4 | 보류·UNKNOWN·프로세스 사망·안전 복구 | 불확실한 효과 재실행 차단, 신규 데이터 보존, 복귀 근거 | 실제 SIGKILL·원장 보류·재실행 차단·별도 승인 복귀 통과. 원격 settlement/운영 복구 인수 별도 |
| 5 | 개인 AWS → 독립 Linux VM | 실제 실행 위치·신규 쓰기·원본 차단·데이터 대조·복구 기록 | 실제 AWS/VM 앱·DB 기동, 엄격한 TLS·인증·업무 쓰기 사전 시험 14개 통과. 네이티브 계획·승인·데이터 이전·전환 미완료 |
| 6 | AI·데이터 위치·목적지 보호·비용·OTel | 같은 실행에 정책·독립 검증·실제 지표·비용 출처 연결 | 기존 계약 재사용 검토 필요 |

로컬 PostgreSQL의 실제 트랜잭션 시험, 실제 브라우저 로그인, 실제 AWS/VM 배포는 서로 다른 검증이다. 로컬 시험의 등록·자격·신뢰 부트스트랩이나 파일 경로 fixture를 운영 인수로 승격하지 않는다. 화면이 PASS·서명·승인 권한을 만들어 내지 않는다.

## 변경과 검증

- `ea8f47d`: 인증된 등록 목록·동결 계획 조회와 선택적 네이티브 UI 호스팅. 기존 API를 재사용한다. 스트리밍 본문 상한, 안전한 issuer URL, 서명 키 캐시 만료를 보완했다.
- `8252fa1`: 공식 `oidc-client-ts` 3.5.0의 Authorization Code + PKCE를 사용한다. 토큰은 메모리에만 보관한다. 화면의 승인·실행 확인은 앱·계획·digest에 결속된다.
- 최초 API 회귀: 90개 통과, 신규 시험 3개는 공통 `service` fixture 연결 누락으로 수집 실패했다. fixture import를 보완하고 전체 service 회귀를 다시 실행한다. 실패한 실행은 삭제하지 않는다.
- 실제 IdP E2E는 공식 Keycloak 26.8.2 arm64 이미지 `sha256:923a431c08971d49727a857e64870d8d63b5bf294a730e5dde729b5138c26c9e`로 준비한다. 로컬 전용 IdP이며 원격 TLS·기업 MFA·운영 인증 인수의 근거로 사용하지 않는다.

원본 증거는 Git에 넣지 않는 `local-dev-records/sova-user-journey-20261119/`에 보관한다. 비밀값·토큰·개인 키는 문서나 공개 증거에 싣지 않는다. 후속 결과와 남은 제약은 실제 실행 후 갱신한다.

## 고정 코드의 사용자 흐름 검증

`836f1caf7a1eaea9fb428bb6a9230cd9fc12c318`에서 세 브라우저 E2E가 연속 통과했다. 실행 `workspace-journey-06`은 201.990초, source hash 328개를 사후 대조했다. 별도 service 회귀 `workspace-api-final`은 104개 통과했다. 로컬 경계 69개 통과·실서비스 전용 18개 제외, TypeScript 53개 통과와 빌드를 확인했다. IdP·PG 컨테이너와 전용 네트워크 제거를 실제 조회했다.

정상 경로는 논리 요청 3개/전송 4회/503 1회, 복귀 경로는 신규 대상 쓰기를 포함해 논리 요청 4개를 보존했다. 사망 경로는 복사 후 실제 SIGKILL, DB 보안 보류 1개, 원본 쓰기 거부와 후속 워커의 재실행 차단을 관측했다. `service_continuity=NOT_QUALIFIED`, `operational_qualification=false`를 유지한다.

앞선 `workspace-journey-05`에서는 정상 경로의 세션 관측 연결이 `ConnectionTimeout`으로 실패하고 리스를 잃었다. 다른 두 사례는 통과했다. 원인은 확정하지 않았고 한도·타임아웃을 늘리거나 자동 재시도해 통과시키지 않았다. 이 실패를 보존하며, 후속 독립 실행 통과만으로 원인 해결·안정성 자격을 선언하지 않는다. 최초 fixture 연결·Docker 네트워크·접근성 실패도 [증거 요약](../evidence/workspace-user-journey-20261119.json)에 남긴다.

## 개인 물리 경로 준비

- 팀 SSO와 팀 tailnet은 사용하지 않는다. 사용자의 질문에 따라 개인 AWS→이 Mac의 VM에는 Tailscale이 필수가 아님을 설명했고, SSM 인증 터널과 로컬 VM 전달 경로로 준비한다.
- 기존 `sova-target`은 조회 후 원래의 정지 상태로 복원했다. 실제 목적지는 별도 `sova-rke2-target`이다. ARM64 RKE2 v1.35.9+rke2r1, 클러스터 UID `9de35591-57a3-4759-bd73-6340e2de0b61`과 VM 마커·machine ID를 대조했다. 호스트 공유 mount가 없으며 기존 namespace·앱·권한은 변경하지 않았다.
- Terraform을 실제 적용해 새 자원 18개를 생성했다. 기존 자원 변경·삭제는 0개다. 계정 `265233844540`, 실행 `b0be270e62`, 인스턴스 `i-04946f0e0c0548c3b`다. 수신 규칙 없음, 발신 443, IMDSv2 hop-limit 1, 암호화·보존 EBS, 비공개 버킷·불변 ECR을 조회했다. SSM Online과 ARM64, 정지 타이머의 절대 시각 `2026-11-19 05:46:31 UTC`를 실제 확인했다. 14:46:31 KST이며 청구액 상한은 아니다.
- 최초 SSM 부팅은 새 역할의 자격을 읽지 못했다. 역할·정책·프로필 연결을 조회하고 아직 앱·DB가 없는 전용 인스턴스만 재부팅한 뒤 Online을 확인했다. IAM·네트워크 범위는 넓히지 않았다. Terraform에도 정책·경로 연결 뒤 인스턴스를 시작하도록 순서를 명시했다. 최초 오류의 모든 원인을 재부팅 성공만으로 확정하지 않는다.
- 공식 nerdctl-full 2.4.1 ARM64의 GitHub 자산 digest·archive 해시를 대조해 표준 containerd·nerdctl·runc·필요한 CNI만 설치했다. BuildKit은 설치하지 않았다. source 마커·개인 계정·타이머를 먼저 검사하고 기존 runtime은 덮어쓰지 않는다. 앱·DB 물리 배포는 별도다.
- 서울 리전 Bedrock의 Amazon 텍스트 모델 목록은 실제 조회했으며, 조회된 채팅 모델은 `INFERENCE_PROFILE` 방식이었다. 이 사실만으로 한국 내 처리나 모든 데이터 단계의 위치를 인증하지 않는다. 실제 profile 대상 리전·로그·보존 근거를 검증하기 전 제한 데이터의 호출은 허용하지 않는다.

남은 순서는 실제 canary 앱 산출물·개인 클라우드/VM 준비 → 실제 등록·자격 → 같은 네이티브 사용자 흐름의 물리 경로 인수 → AI·목적지 보호·비용·OTel 연결이다. 작업을 계속하며 팀·다른 작업 트리에는 반영하지 않는다.

## 같은 산출물의 이미지·런타임 인수

로컬 서비스 회귀는 `a22c59b` 기준 124개 통과, 소스 해시 49개 대조, clock 검사·전용 컨테이너/네트워크 정리 확인이다. [회귀 증거](../evidence/canary-service-regression-20261119.json)는 AWS/VM 이전 성공과 구분한다.

이미지는 처음부터 취약점 0건이 아니었다. 첫 Python slim 이미지 HIGH 103·CRITICAL 3, 새 slim 패치 HIGH 48, Alpine 기반 HIGH 16을 발견했다. 필터나 예외 없이 기반 이미지 교체·정확한 vendor 패치·불필요한 pip 제거로 보완했다. PostgreSQL upstream도 사용하지 않는 gosu의 오래된 Go 코드 때문에 차단됐다. 항상 UID70으로 시작하도록 바꾸고 해당 도구를 실제 제거했다. [각 산출물·검사 기록](../evidence/canary-image-preflight-20261119.json)에 실패와 최종 결과를 함께 남긴다.

- 최종 앱 manifest: `sha256:f80bc08328b0f962151b949706589bd5db3a12803dfa3096fb700bd3fad5e208`, UID/GID 10001.
- 최종 DB manifest: `sha256:01f80835db480f8403d638051eff0ace599264a908bad70a214b8952173363c5`, UID/GID 70.
- 두 산출물 모두 Trivy 0.76.2의 모든 심각도·전체 패키지 검사에서 발견 0건이다. 이 로컬 preflight는 registry에 결속된 정식 보안 admission이나 운영 자격을 대신하지 않는다.
- 같은 실제 앱·DB 산출물로 13개 검사를 통과했다. HTTP 주문·재전송·조회, 업무 효과 1회, 정상 TLS/SCRAM, 잘못된 CA·호스트명·비밀번호/평문/타 DB 거부, 예상하지 않은 역할 멤버십과 NOLOGIN 차단, 비루트·읽기 전용 앱·capability 제거를 확인했다. [런타임 증거](../evidence/canary-runtime-acceptance-20261119.json)는 AWS/VM 이전 증거가 아니다.
- 첫 인수는 제한된 초기화 도우미에서 실패했다. 두 번째는 임시 초기화 서버의 socket 준비를 실제 TCP 준비로 잘못 읽어 SQL이 종료 시점과 겹쳤다. 실제 TCP 서버를 기다리도록 고친 세 번째 실행이 통과했다. 단순 sleep·자동 재시도로 통과시키지 않았고 실패와 자원 정리 기록을 보존했다.
- 물리 source/target용으로 DB별 다른 SCRAM 비밀번호와 TLS leaf를 준비했다. CA 개인 키는 Mac에만 둔다. source 전용 Secret과 정확한 OCI 산출물을 전달해 앱·DB를 실제 기동했다. 네이티브 등록·승인·이전은 아직 별도다.

## 실제 개인 AWS·VM 사전 시험 — 이전 완료와 구분

전용 목적지 namespace는 `sj-b0be270e62`, UID는 `565b91c4-4f6e-4d06-94c6-9f8803afa6c9`다. 새 19개 Kubernetes 자원만 생성했고 기존 namespace·앱은 변경하지 않았다. 두 워크로드는 비루트·읽기 전용 rootfs·capability 제거·자원 상한을 사용한다. NetworkPolicy 선언만으로 실제 통신 거부를 PASS 처리하지 않는다.

이 Mac의 FileVault는 꺼져 있었다. 전체 Mac 설정을 바꾸지 않고 목적지용 새 파일 한 개에 LUKS2 AES-XTS 512비트/Argon2id 볼륨을 준비했다. 포맷 전 새 backing file과 mapping을 대조했고 잘못된 키 거부를 확인했다. 키는 표준 `keyring` 25.7.0의 macOS Keychain에만 저장·재조회했다. VM 디스크나 평문 키 파일·AWS에는 남기지 않는다. 이는 VM 데이터 볼륨의 통제이며, 개발 PC·제어면의 모든 비밀정보가 저장 시 보호됐다는 주장은 아니다. PVC는 Retain이고 DB 시작은 암호화 볼륨의 실행 마커를 확인한다. 재부팅 후 unlock·운영 복구 인수는 별도다.

실제 검사에서 두 설정 문제를 수정했다.

- 내부 CNI bridge에는 호스트 IPv4 경로가 없어 SSM에서 앱·DB에 닿지 않았다. 해당 bridge의 호스트 주소만 추가하고, 컨테이너가 새로 시작하는 host-directed 요청 및 외부 forwarding을 먼저 차단했다. 공개 수신 포트·컨테이너 default route는 추가하지 않았다. 방화벽·경로는 재부팅 후 재인수가 필요하다.
- 새 인증서에 엄격한 X509 검증에 필요한 식별자 확장이 빠져 있었다. 검증을 끄지 않고 SKI·AKI를 추가해 새 입력 revision으로 재발급했다. 키·비밀번호·원래 만료 시각은 유지했다. source의 인증서만 원자 교체하고, 데이터 0건·목적지 writer NOLOGIN을 확인한 뒤 전용 워크로드의 새 불변 Secret 참조만 CAS 변경했다. 기본 HTTP 헬스체크도 실제 HTTPS·신원 검증으로 고쳤다.

[실제 사전 시험 14개 증거](../evidence/personal-aws-vm-preflight-20261119.json): 양쪽 DB의 다른 system identifier와 TLS, 앱 HTTPS의 엄격한 CA·호스트명 검증, writer 권한·초기 활성 상태, 무인증 요청 거부, 출발지 주문·재요청·조회, 잘못된 DB 호스트명·평문 시작 거부를 확인했다. 동일 키 두 번 요청의 업무 효과는 source `(1,1,1)`, target `(0,0,0)`이다. target의 NOLOGIN과 HTTP 503을 함께 관측했지만, 실제 활성화 후 정상 쓰기는 아직 양성 대조군으로 남아 있다.

연결은 개인 `default`의 AWS SSM과 local VM의 호스트 키를 고정한 SSH다. Tailscale이나 공개 앱·DB ingress 없이 Mac loopback 네 개를 사용한다. 최초 listener 준비를 실제 목적지 준비로 오인하지 않았고, 실패 실행은 timeout·인증서 오류로 보존했다. 플러그인 누락 실패의 소유 프로세스를 정리하고 AWS 서명·공증·ARM64·버전이 확인된 Session Manager plugin 1.2.896.0을 명시했다.

다음은 표준 HAProxy의 안정 진입점 → 실제 자원에 결속된 등록·자격 → 같은 네이티브 API/계획·독립 승인·워커 실행 → 데이터·새 쓰기·복귀 검증이다. 현재 `migration_complete=false`, `operational_qualification=false`, 무중단 미자격을 유지한다. 실제 위치 대신 DB 주석만 읽는 기존 placement probe를 운영 위치 증거로 승격하지 않는다. 원격 효과 settlement와 제한된 복원 시험의 운영 한계도 유지한다.

### 개인 AWS → VM 실제 진입점과 호스트 워커 준비

- 전용 네임스페이스의 HAProxy 3.4.8 비루트 이미지 두 실행본을 사용한다. 진입점은 아직 AWS source만 가리킨다. 재시도는 0이며 앱의 side/digest 헤더를 프록시가 만들지 않는다.
- 로컬 SSH 고정 연결을 거쳐 실제 진입점의 HTTPS `/healthz`가 200을 반환했다. 엄격한 X509 체인·호스트명 검증과 앱이 반환한 source 및 고정 digest를 확인했다. 이것은 데이터 이전·전환 성공 근거가 아니다.
- 준비 중 기존 SSM 세션 두 개가 유휴 만료된 것을 관측했다. 원래 개인 EC2·포트만 재연결한 뒤 HAProxy source 준비 상태가 돌아왔고 실제 HTTPS 응답을 검증했다. 터널 수명도 실행 전 재검증 대상이다.
- 네이티브 `run-worker`에 명시적인 `SOVA_WORKER_IDENTITY=host` 구성을 추가했다. 실제 PID와 시작별 nonce를 사용하며 Pod 신원을 함께 주면 거부한다. 기존 Kubernetes 기본값은 유지한다.
- 호스트 워커는 Kubernetes API를 조회하지 않고 quiescence 제공자를 두지 않는다. 로컬 프로세스 종료만으로 원격 SQL 완료를 주장하거나 불명확한 효과를 자동 재실행할 수 없다. 상태 조회용 health listener는 loopback에만 바인딩한다.
- 관련 설정·시작·서비스 시험: **73 통과, 실환경 조건부 18 제외**, Ruff 통과. 첫 실행의 5건 실패는 시험 실행의 PyMySQL 경로 누락이었으며, 기존 격리 의존 경로를 포함해 재실행했다. 제외를 실환경 통과로 합산하지 않는다.
- 남은 범위: 실제 개인 환경의 원장·등록·독립 승인·자격 프로필·증거 수집·워커 설정, 데이터 권한 전환과 반대 방향 복귀. 기존 로컬 fixture 신뢰 등록·watermark를 개인 AWS 실측으로 바꾸어 표시하지 않는다.
- 특히 현재 PG의 DB comment 기반 zone 확인은 실제 위치 증명이 아니다. 이를 근거로 사업 데이터·백업·감사 기록 위치를 모두 통과시켜서는 안 된다. 확인되지 않은 위치 통제는 차단 상태를 유지한다.

#### 네이티브 실제 경로 조회와 권한 거부

기준 `6749cf7`의 `observe_entry.py`로 실제 개인 VM의 API CA·namespace UID·Service UID를 대조했다. 메모리에서만 사용하는 10분짜리 전용 ServiceAccount 토큰으로 네이티브 Service 경로를 읽고 실제 HTTPS 요청 3회의 side와 비교했다. 모두 `source_orders`였다. Secret 읽기·다른 Service 읽기·다른 namespace 조회는 실제 403으로 거부됐다. [공개 검증 결과](../evidence/personal-native-entry-20261119.json).

이 검증에서는 경로·SQL·앱 데이터·기존 정책을 변경하지 않았다. Service 경로의 선택적 실제 HTTP observer를 추가했으며, 다른 side·HTTP 503·외부 Endpoint가 포함된 경우 성공으로 판단하지 않는 회귀 시험을 포함했다. 관련 99개 통과, 실환경 조건부 18개 제외. 최초 sandbox 실행의 loopback bind 실패는 권한이 필요한 동일 시험을 승인된 환경에서 재실행해 확인했다. `migration_complete=false`와 `operational_qualification=false`는 유지한다.

### 개인 네이티브 등록·워커·실측 후속 결과

- `6b64990` 기준 실제 개인 AWS·VM PG 17.12를 다시 관측하고, 실제 브라우저 Authorization Code + PKCE(S256)로 앱 계약·출발 프로필·목적지 프로필을 네이티브 API에 등록했다. VM 암호화 볼륨 위 별도 제어 DB에 등록 3건, 계획 0건을 확인했다. 토큰은 브라우저 영속 저장소에 남지 않았다. [결과](../evidence/personal-native-registration-20261119.json) · [실제 화면](../evidence/personal-native-registration-20261119.png).
- 이 IdP는 실제 Keycloak을 실행한 **로컬 시험용 IdP**다. 기업 SSO·MFA·실제 두 사람의 승인을 증명하지 않는다. 두 번의 100초 시작 실패는 보존했다. 초기 Quarkus 빌드가 약 135초 걸린 로그를 확보한 뒤 별도 300초 콜드 시작 예산에서 로그인까지 확인했다. 앱 이전 SLO를 늘린 결과가 아니다. 시험 API·IdP 컨테이너는 종료·정리했다.
- 어댑터·의존성 조사·방향별 자격이 없는 요청은 실제 네이티브 컴파일러가 `422 / Nothing registered as capability_manifest not-qualified`로 거부했다. 일반 404를 성공적인 보안 거부로 셈하지 않는다. 신뢰 등록·서명·watermark·자격을 fixture로 주입하지 않았다.
- `35c6b35` 기준 실제 네이티브 호스트 워커와 VM 원장을 연결했다. 실제 PID 기반 소유자, health 3회, 안전 종료, 승인/효과 0건 유지를 확인했다. 런타임의 이력 삭제·마이그레이션 기록 추가·스키마 생성·업무 데이터 읽기는 **실제 SQLSTATE 42501**로 거부됐다. [검증 결과](../evidence/personal-native-host-worker-20261119.json).
- 준비 과정의 slotted 정본 객체 직렬화 오류와 `offline` 모드 오기는 실제 시작 전에 거부됐다. 각각 `asdict`, 정본 `offline_copy` 및 실제 catalog parser 사전 검증으로 수정했고 실패 출력과 새 초안 리비전을 보존했다. 승인된 계획·업무 데이터·경로를 수정한 것은 아니다.
- API의 OIDC 설정과 워커의 원장·증거 신원을 분리했다. 워커가 실제 사용하지 않는 가짜 IdP 주소를 요구하지 않으며, API는 여전히 실제 OIDC 설정 검증을 요구한다.
- `a75e486`에서 선택적으로 Service UID를 고정하고, PATCH가 UID와 resourceVersion을 함께 검사하도록 했다. 자원이 같은 이름으로 재생성되거나 HTTP 표본 수집 중 바뀌면 성공으로 인정하지 않는다. 개인 워커 설정은 이 UID를 포함한다. **교체 자원·CAS 회귀는 단위 시험으로 검증했으며, 실제 잘못된 UID PATCH 시험은 자격 만료로 접속 전에 차단되어 미실행**이다. 앞선 실제 경로 조회 3회·403 검증과 합산해 live mutation guard PASS로 표시하지 않는다.
- 최종 관련 경계 회귀: **169 통과, 실환경 조건부 18 제외**, Ruff 통과. 새 설정 분리 이후 기업 로그인·전체 데이터 전환을 다시 실측한 것으로 표시하지 않는다.

### 6번: 비용·AI·관측의 실제 확인과 미완료

[개인 환경 관측](../evidence/personal-environment-20261119.json)에서 공식 AWS Price List의 서울 `t4g.small` Linux/Shared 단가는 시간당 USD 0.0208이었다. 청구액이 아니며 저장소·네트워크·백업·운영·공유 비용과 로컬 VM TCO는 미확인이다. 누락을 0으로 채우거나 더 저렴한 목적지로 판정하지 않는다.

Bedrock `apac.amazon.nova-lite-v1:0`의 실제 모델 리전은 서울·도쿄·오사카·뭄바이·싱가포르·시드니를 포함했다. 계정 호출 로깅 미설정은 공급자 보관·지원 접근 위치가 없다는 근거가 아니다. 모델 호출은 0회이며 위치 정책 승인은 미완료다. Harbor는 실제 실행 환경에 연결하지 않았다.

기존 Collector 0.164.0은 HIGH 2·UNKNOWN 1·MEDIUM 2를 발견했다. [공식 0.165.0 릴리스](https://github.com/open-telemetry/opentelemetry-collector-releases/releases/tag/v0.165.0)의 정확한 ARM64 digest 후보도 검사했으나 HIGH 0·UNKNOWN 1·MEDIUM 1이 남았다. 두 이미지 모두 **배포 승인 BLOCK**이다. 무시 목록·심각도 제외·임의 예외를 넣지 않았고 새 Collector를 기동하지 않았다. 현재 앱에 실제 OTel SDK/Collector가 연결됐다는 근거가 아니다. [검사 기록](../evidence/collector-preflight-20261119.json).

### 17:31 KST 시점과 남은 실제 경로

[시험 창 종료 확인](../evidence/personal-trial-window-closed-20261119.json): 개인 AWS source는 자동 중지됐고 EBS는 연결·보존 상태이며 삭제 설정은 꺼져 있다. 원래 자격 만료를 연장하거나 검사 우회를 하지 않았다. 이미지·실제 앱·PG 연결·진입점·콘솔 등록·원장·워커 기동 근거는 해당 관측 시점의 기록이다. 현재 서비스가 가동 중이거나 데이터 이전이 끝났다는 뜻이 아니다.

다음 준비 범위는 (1) 실제 source/target 프로필에 대한 방향별 기능 자격 및 검증자 신뢰 등록, (2) 모든 writer/controller를 포함한 현재 의존성·변경 수집, (3) 사업 데이터·백업·감사별 검증된 위치 근거, (4) 독립 승인과 네이티브 원장/워커를 통한 실제 권한·데이터·경로 전환 및 신규 쓰기·복귀, (5) 자격을 갖춘 관측 이미지·실제 AI/Harbor·완전한 비용 근거다. DB comment, 테스트용 신뢰·계정, 성공한 health만으로 이 빈칸을 채우지 않는다. **여섯 단계 전체는 미완료**다.


## 2026-12-07 브라우저 재검증

실제 Chromium·Keycloak PKCE와 전용 TLS PostgreSQL을 사용해 세 사용자 흐름을 한 스위트에서 확인했다. 브라우저에서 계획을 만들고 작성자와 다른 계정이 승인했다. 실제 HTTP 워크로드와 효과 원장의 기록이 화면에 연결됐다.

| 흐름 | 확인한 결과 |
| --- | --- |
| 정상 이전 | 확정한 논리 요청 3건과 대상 DB가 일치했다. 차단 중에 받은 503 1건을 남겼다. |
| 적용 직후 실행기 종료 | 실제 SIGKILL 후 보안 보류와 미확정 상태가 화면에 나타났다. 원본 쓰기 차단과 후속 워커의 재실행 제한을 확인했다. 확정 요청 1건에 대한 데이터가 일치했고 차단 요청 2건을 기록했다. |
| 별도 승인 원복 | 이전 계획과 다른 승인·세대로 원복했다. 목적지 운영 중에 확정한 주문을 포함해 원본에서 4건을 확인했다. 차단 중 503 1건을 기록했다. 원복 워커의 완료 대기는 9.01초였다. |

첫 시험에서는 기본 IdP의 준비 기한을 넘었다. 최적화한 기존 이미지로 반복했고, 원복 준비 때 시험 검증기의 키 유효기간도 바뀌어 기존 계획이 차단되는 문제를 확인했다. 기존 서비스 시험과 동일한 고정 유효기간을 재사용하고 scope만 확장했다. 별도 반복에서 보류의 미래 시각과 원복 워커의 20초 관측 기한 문제를 각각 확인했다. 시험 보류는 관측한 DB 시각을 사용하고 원복 워커에는 브라우저 대기 이내의 별도 시험 기한을 적용했다. 실제 제품의 증거·원복 정책과 운영 예산은 그대로 적용한다.

최종 세 시험과 시계·DB·IdP·네트워크 제거가 통과했다. 원문은 `local-dev-records/sova-20261207-complete-browser-b/journey`에 있다. 시험 IdP와 인벤토리, 진입점 및 업무 입력을 사용하는 로컬 통합 자격이다.

## 2026-12-08 계획별 워크로드 지도

콘솔은 선택한 계획의 불변 의존성 조사와 승인된 환경 범위를 읽는다. 현재 배포의 인증된 HTTP 관측과 실행 원장의 적용된 보안 보류를 자원별로 표시한다. 같은 자원 이름으로 배포가 교체되면 이전 관측을 사용하지 않는다. 인접 노드에는 등록된 필수 의존성을 기준으로 영향 가능성을 표시한다. 오래된 계획의 지도는 과거 조사로 표시한다.

실제 TLS PostgreSQL 시험 8개에서 현재 배포 관측, 범위가 일치하는 보류, 회복 관측, 의존성 교체, 역할 제한을 확인했다. 콘솔 시험 121개와 빌드가 통과했다. 실제 Chromium과 Keycloak으로 정상 이전을 실행했고 워크로드 지도, 세 건의 주문 대조 및 좁은 화면의 가로 넘침 여부를 확인했다. 원문은 `local-dev-records/sova-native-workload-map-20261208-imPVmp`와 `sova-workload-map-browser-20261208-El7XaE`에 있다. 이 브라우저 묶음의 후속 사례는 시험 도중 소스의 DB 스키마가 바뀌어 중단됐다.

### 네이티브 PostgreSQL에서 콘솔 세 경로 재검증 (2026-12-08 KST)

`7a391e4`의 제품 코드와 현재 네이티브 시험 실행기를 고정했다. 각 사례에서 별도의 TLS PostgreSQL을 띄우고 실제 Chromium·Keycloak로 로그인과 승인·실행을 확인했다. 두 사용자가 PKCE 로그인을 별도로 했으며, 계획 작성자의 자기 승인은 HTTP 403으로 거부됐다. 세 사례 모두 워크로드 지도를 표시했고, 390px 화면의 가로 넘침과 브라우저 오류는 0건이었다.

| 사례 | 확인한 결과 | 확정 주문 | HTTP 실패 응답 |
|---|---|---:|---:|
| 정상 이전 | 원본·목적지와 클라이언트 주문 대조 일치 | 3 | 1 |
| 실행기 종료 후 보안 보류 | 실제 SIGKILL 이후 미확정 상태 유지, 적용 대상 노드 하나만 보류 표시, 후속 워커의 재실행 차단 | 1 | 2 |
| 원복 | 전환 승인과 별개의 복귀 승인으로 대상지의 신규 쓰기까지 원본에 보존 | 4 | 1 |

시계 교차 검사와 시험용 DB·IdP 자원 정리를 모두 확인했다. 원본은 비공개 `local-dev-records/sova-native-workload-journey-20261208-ZPb9yM`의 사례별 `run.json`과 `workspace-user-journey-*.json`이다. 결과 JSON SHA-256은 정상 이전 `f412d65975b35baee95366ccbf383f69329de497a16c113c9851a2d48c7f0c6f`, 보류 `73eed2f9ce133c746f6053d0a64bd0dca3e1a11de8f6411db69e18560a8d8d37`, 원복 `db19da8a011a54dafba9c9a6f2aa6a430c63299d03a6440ddf115f29284e2815`다.

세 사례는 동일 호스트의 시험 DB와 미리 등록한 시험 어댑터를 사용했다. 고객 AWS→온프렘 이전, 무중단 자격과 운영 자격은 이 결과에서 부여하지 않았다.

## 12월 15일 동일 콘솔 계획에서 쓰기 차단 중 주문 접수

`e92eb6d`의 콘솔과 실제 Keycloak, Chromium, PostgreSQL을 사용해 정상 이전·장애 보류·원복을 각각 확인했다. 기존 업무 API의 직접 요청에서 차단 응답을 관측하는 시험을 유지하고, 같은 경로 저장소를 사용하는 별도 HTTPS 주문 접수기와 영속 대기열을 추가했다.

- 정상 이전에서 원본 쓰기 봉쇄 중 최초 요청은 HTTP 202였다. 그 시점에 양쪽 업무 DB에 주문이 없었으며, 전환 뒤 대상 DB에서 영수증·금액과 일치하는 한 행을 확인했다. 같은 주문을 다시 제출했을 때 기존 영수증을 반환했고 행은 여전히 한 건이었다.
- 복사 직후 작업자 종료로 실행이 보류된 경우에는 같은 접수 번호로 조회할 수 있었다. 양쪽 업무 DB에 주문이 없었고 접수 상태를 유지했다.
- 별도 승인으로 원복한 경우에는 전환 중 접수한 주문을 원본에서 다시 읽었다. 실제 HTTPS 경로의 원본 표지와 원래 영수증이 일치했다.

세 실행 모두 독립 운영자 승인과 워크로드 지도, 시험용 PostgreSQL·인증 서버·네트워크 정리를 확인했다. 이 시험에서 계정과 Edge는 로컬 등록이다. 운영 가용성 자격은 발급하지 않았다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/durable-journeys`에 있다. 정상·보류·원복의 실행 보고서 SHA-256은 각각 `942ceb72bcab9861d8c3693d4579de762c6cda5a2426609f00bb20e6cb1e1f33`, `6ab0f27c08cc4075a3931c1c85ed5a2c79fd22adf33255a453040c43566d2c4f`, `b583d8f4a9872f42c528a73264162bad5a8bacf17d07e1fa381d3dd4ae8786cb`다.

### 독립 DB와 원복 중 주문 접수

`8496ecb`에서 원본·목적지·제어 PostgreSQL을 같은 Mac의 독립 프로세스로 구성하고 각 서버에서 클라이언트 인증서 없는 연결을 거부했다. 실제 브라우저와 별도 승인 계정으로 정상 이전·장애 보류·원복을 다시 통과했다. 이전 중 202를 받은 주문은 목적지에서 한 건 처리됐고, 실행 결과가 미확정인 경우에는 접수 상태로 남았다. 원복의 양쪽 쓰기가 닫힌 동안 새 주문도 202를 반환했다. 경로가 원본으로 열린 뒤 이 주문을 원본에서 한 건 확인했고 목적지에는 남지 않았다. 이전 중 접수한 주문의 영수증도 원복 뒤 그대로였다.

첫 원복 시험에서 브라우저가 JSON 체크포인트를 저장하는 순간 시험 감독기가 빈 파일을 읽어 실패했다. 브라우저 시험기는 파일을 완성한 뒤 원자적으로 게시하도록 수정했다. 수정 뒤 동일한 원복을 반복했고 세 사용자 흐름과 DB·인증 서버·네트워크 정리가 통과했다. 기존 동일 DB 경로의 작업자·실행 복구 회귀 5개도 통과했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/{main-journeys,roundtrip-journey,worker-regression}`에 있다. 정상·보류·원복 보고서 SHA-256은 각각 `8333ff44cf31928e882e3f957603407c982dfee81aea8c9d4e78c6bc9abc4c23`, `ebe51c85cef2d00c001f8a71ccbb37e23ceda44d405181e82d340111988a3f17`, `df4fd14faeaf5fa32b2ab890b8d421e31b81a27f3714e4f8845d728909f10ccf`다. HTTPS 주문 접수와 DB 서버 분리를 검증한 로컬 시험이며 운영 Edge와 외부 AWS 계정은 사용하지 않았다.

### 고정 HTTPS 진입점과 재시작 뒤 경로

`b7124f2`에서 HAProxy 3.2.28을 공식 소스로 빌드하고, 두 독립 앱의 TLS 인증서를 각 upstream에서 검증하도록 등록했다. 브라우저가 승인한 계획을 소비한 별도 작업자는 실제 HAProxy Unix 소켓과 디스크 map을 사용했다. 동일 HTTPS 주소에서 요청을 보내고 실제 응답의 환경 표지를 대조했다.

- 정상 이전 뒤 HAProxy를 재시작해 목적지가 계속 응답하는 것을 확인했다.
- 실행기 종료로 보류한 뒤 HAProxy를 재시작해 원본 경로 유지와 쓰기 차단을 확인했다.
- 원복 시험에서는 목적지와 원본에서 각각 재시작했고, 같은 URL의 실제 응답과 양방향 쓰기 차단 중 접수한 주문의 영수증을 확인했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/edge-journeys`에 있다. 정상·보류·원복 실행 보고서 SHA-256은 각각 `ea643ee19a2b700719495f703033cb6cee41901c9e97a01a8d37420532fbfafe`, `747ec3686beee325b222e0c34414a413a596a2fa5e16406a5addf18d44f8beb3`, `252d2875fccee220f49fc1352eda31c56dde9d9d24ae34dc554189ceb74d2360`다. 이 시험은 Mac 위의 전용 HAProxy, 시험용 IdP, 독립 TLS PostgreSQL에서 실행했다. 고객 공개 진입점의 네트워크 장애와 부하 한도는 별도 인수 범위다. [HAProxy 소스와 체크섬](https://www.haproxy.org/download/3.2/src/)

### Linux VM의 목적지 PostgreSQL

목적지 DB를 Docker Desktop의 arm64 Linux VM 안으로 옮겼다. 고정 이미지의 PostgreSQL 17에서 앱 계정의 SCRAM과 상호 TLS를 요구했다. DB의 공개 포트는 Mac 루프백으로 제한했고, Mac의 별도 원본·제어 DB와 실제 HAProxy를 사용했다. 실제 Chromium에서 두 신원으로 계획을 작성하고 승인했다. 주문 API와 HAProxy는 Mac에서 실행했다.

| 시험 | 결과 | 실행 보고서 SHA-256 |
| --- | --- | --- |
| 정상 이전 | 목적지 응답과 신규 주문 일치 | `0b0fde06814a386b4597bf0b7bd14eff253f95f86454429b52edfe18f3429dfc` |
| 작업자 종료 | 원본 경로 유지, 신규 주문 미확정, 재실행 차단 | `339482e7176a9e6b6d9de9b572887cf145ed955c6aeb2fa2640929e05fb624ed` |
| 원복 최초 시험 | 전환 직후 직접 주문 요청이 HTTP 503을 받아 중단 | `3490812b3996e4edcb8f4770c921c2db16e1162f6b8abf8738c4604271376b0d` |
| 원복 재시험 | 별도 승인으로 복귀, 정지 구간 주문의 원본 정착과 목적지 미반영, HAProxy 재시작 뒤 원본 응답 확인 | `83121178b24b89e32324ac7d0042fc880d5cc7a1fb6afffdff4114f31cd2d0d2` |

최초 원복 실패 뒤 PostgreSQL 오류 단계·SQLSTATE와 HAProxy가 관측한 응답·시간을 비공개 시험 기록에 추가했다. 원복 재시험은 통과했고 첫 503의 원인은 미확정으로 남아 있다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/{linux-target-retry,linux-diagnostic.jDSJ6V}`의 각 `run.json`이다. 앞의 세 사례는 `cce2b85`, 재시험은 `e1d784d`에서 실행했다. 시험용 DB·컨테이너·브라우저 로그인 서버 정리를 확인했다.

### 실제 개인 AWS EC2에서 Linux VM으로 전환과 원복

`e1d784d`에서 서울 리전의 전용 EC2에 주문 앱과 PostgreSQL을 띄웠다. Sova의 HAProxy는 EC2 앱의 TLS 이름과 배포 표지를 확인했다. 목적지 앱과 Edge는 Mac에서 실행했고 목적지 PostgreSQL은 Linux VM 안에서 실행했다. 두 신원이 브라우저에서 로그인해 계획을 작성하고 전환과 복귀를 각각 승인했다. 전환 뒤 목적지 응답과 쓰기를 확인한 시점에서 원복을 시작했으므로 전환 후 안정화 단계는 이 사례에 포함하지 않았다.

- 전환 중 접수한 주문은 HTTP 202 이후 목적지에 한 건 저장됐고, 원복 뒤 원본에서 같은 영수증을 읽었다.
- 원복 중 접수한 별도 주문도 HTTP 202였다. 원복 뒤 원본에 한 건 저장됐으며 목적지에서는 발견되지 않았다.
- 등록된 한 HTTPS 주소에서 목적지와 원본 전환을 확인했고, 각 경로에서 HAProxy 재시작 뒤에도 같은 환경이 응답했다.
- 직접 호출한 논리 주문 4건을 모두 대조했다. 쓰기 차단 중 의도한 HTTP 503이 한 번 있었고 미확정 커밋은 0건이었다. 운영 무중단 자격은 발급하지 않았다.
- 시험에 소유권을 붙인 AWS 인스턴스·디스크·접속 엔드포인트·네트워크와 임시 서비스 연결 역할을 정리했다. 목적지 DB와 시험 로그인 서버도 제거했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/aws-browser-failback.fmRUJB`에 있다. 실행 보고서 SHA-256은 `5752ede98cbb5117b24c9b3f35a164d0c6367a48af09a28838510f61e01f9205`, 브라우저 업무 대조 보고서는 `847eff029caedc2876f495bb0ce269feda7311e348a5d3c5b893a64f859d48a9`, AWS 준비·정리 기록은 `b43c7ed0ea799fc9f2be5b51495922ae21b2c10390087e1b2ed0a3b8308d2905`다. 계획 등록과 승인 신뢰는 전용 시험 환경의 설정을 사용했다.

### Linux VM에 앱과 DB를 함께 실행

`6d93414`는 목적지 DB와 주문 앱을 한 Linux VM의 전용 브리지에 실행했다. 앱의 읽기 전용 볼륨에는 등록한 DB의 CA, 클라이언트 인증서와 비밀키, 일반 앱 역할의 SCRAM 정보를 제공했다. 앱은 이미지에 고정된 비루트 사용자로 실행했다. Sova의 HTTPS 진입점은 목적지의 TLS 신원과 실제 OCI manifest를 확인했다. 목적지에 전환한 경우 실제 주문 응답과 DB 행을 함께 대조했다.

정상 이전·장애 보류·원복 세 사례 모두 통과했다. 장애 보류 중에는 목적지 앱 준비만 확인하고 요청 경로는 원본에 유지했다. 원복 뒤에는 쓰기 차단 중 접수한 주문이 원본에 한 건만 남았다. 시험 중 모든 DB와 전용 네트워크, 앱 컨테이너·자격 볼륨을 회수했다. 사례마다 같은 구성의 Mac 원본 DB를 새로 실행했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/{linux-app-identity.h8mlju,linux-app-final.zANn88}`이다. 정상·보류·원복 실행 보고서 SHA-256은 각각 `72c69895b93a8e7e6d16607b2b0d4f42ebda949a06b34a0b496aada448bb57bf`, `8e1d30cb2f30fbf49280c988c1d286921fc2212fe5b0dbd01be3278ef7b66807`, `e72f19469512cc2a2c64cc494d58a6e80cd8726fa0c01728fff85d4b1254e5f9`다. 대상 앱을 호스트 사용자로 실행한 첫 시도는 파일 권한에서 중단됐고, 이후 시도에서 앱의 등록 항목을 계약에 맞춘 뒤 재검증했다.

같은 소스로 AWS 서울의 전용 EC2를 실제 출발지로 사용해 전환 후 안정화까지 통과했다. 출발지의 TLS 앱과 PostgreSQL, 목적지 Linux VM의 고정 OCI 앱과 mTLS PostgreSQL, 기존 HTTPS 진입점을 사용했다. 직접 호출의 논리 주문 3건을 모두 대조했다. 의도한 쓰기 차단 응답 HTTP 503은 한 건이었고 미확정 커밋은 0건이었다. 별도 내구 접수는 차단 중 HTTP 202, 전환 뒤 목적지의 단일 행을 확인했다. 프록시 재시작 뒤 목적지 응답과 시험 자원 제거를 확인했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/aws-linux-app-complete.9rXeDJ`이다. 실행·사용자·AWS 정리 기록의 SHA-256은 각각 `b0f169801a91e7cf27bc2a7fd7551b9b03eb8f45939cc669761ca88cc2e26837`, `bf6c23151e24779c9a468cdeb2ccef4c0e9585efc8be62ea3b93f0a38eb65409`, `f50279b11638afd8952db60e690eddd602dbfb0e3933c4527df270610b07f3c7`이다. 이 정상 전환과 앞의 EC2 원복은 별도 실행이다. 계약 부하에서의 고객 운영 가용성과 배포 인수는 남아 있다.

### 패치 이미지와 워크로드 지도의 실제 응답

`162b45a`의 새 주문 앱을 Linux VM에서 실행해 정상 이전·장애 보류·원복 세 사례를 통과했다. 목적지에 전환한 뒤 등록한 `/healthz`의 HTTPS 응답, 환경과 이미지 표지를 대조했다. 시험 관측자는 확인된 응답을 전용 PostgreSQL 쓰기 역할로 적재했고, 콘솔이 같은 계획·앱·배포의 노드를 정상으로 표시했다. 장애 보류에서는 원본 경로를 유지했고 목적지 노드는 미확인으로 표시됐다. 그래프의 다른 노드와 인가·신뢰 설정에는 기존 시험용 등록을 사용했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/patched-linux-map.apG4vN`이다. 정상·보류·원복 실행 SHA-256은 각각 `482c78ef815ee7b391728c07a38828a4aee1219be916d384f4b0199b4a55090b`, `5bc782f81a100706950f18b95c060fdceee35ce6050182dd66af5a6b3cee9b23`, `4c1cc73394dbe31d9a88723c8a60017a9ad5f2170b8c227bd06c82e276dec907`이다. [패치 이미지 검사](../design/sandbox.md)

같은 `162b45a`를 사용한 별도 실행에서 개인 AWS EC2의 실제 TLS 앱·PostgreSQL에서 Linux VM의 패치 앱 `sha256:6f726f4606e5f6c7b2300e5b27b9f9df85a21a867259d6ce41dc20317abc65b9`과 PostgreSQL로 전환했다. 브라우저에서 실제 목적지 응답과 같은 계획의 워크로드 지도 표시를 확인했다. 논리 주문 3건이 모두 확인됐고 의도한 쓰기 차단 응답 HTTP 503은 한 건이었다. 별도 주문 접수는 차단 중 HTTP 202를 반환하고 대상 DB에 한 행만 남겼다. 이 실행의 데이터 무결성은 충족했고 계약 부하에서의 지속 가용성은 미자격이다. 시험 EC2·네트워크·접속 자원과 임시 역할을 회수했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/aws-patched-linux-map.fop8kS`이다. 실행·사용자·AWS 정리 원문의 SHA-256은 각각 `4a8b20f8f94d437466b6fc44ce2f628b5bd4a036cf9457d05a8f491f41428524`, `91dc710bd641bf1fecf31aa0bf1edf8c7401d9b59397be52f9323c66f9745d03`, `ef5a10c5394a971e8f6bff151f08f52a97abf8def82959546c188bbc843e3fc2`다.

### 패치한 앱과 PostgreSQL을 함께 실행

`cd4c37a`에서 주문 앱과 PostgreSQL 17.12의 검증된 arm64 이미지를 같은 전용 Linux VM에 실행했다. 앱은 UID 10001, DB는 UID 70으로 기동했다. 실제 브라우저의 정상 이전·장애 보류·원복 세 사례를 통과했다. 목적지 DB가 인증서 없는 연결을 거부했고 완료 뒤 DB·브리지·자격 볼륨이 제거됐다. Mac의 독립 원본을 사용했다. 이번 두 이미지 동시 검증 범위는 로컬이고, 앞의 AWS 실행과 구분해 보존했다.

정상·보류·원복 실행 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/patched-app-and-pg-journey.6cfBXB`이며 SHA-256은 각각 `b303695668e43cce524d6ce50978b1123733f4a1eba6cc920ef79b21f458400f`, `81cc8a90dc7b4c2572dbd09ad6dc40cd2336bcec8eb2207cfe08533b92908972`, `a5c380bdef0d492db9c8ebb478f057ed4a58f8394af4a4da0ab0e28d3be64c8f`다.

`5b589f6`에서는 같은 두 패치 이미지를 목적지에 두고 실제 개인 AWS EC2에서 전환과 AWS 복귀를 모두 수행했다. 논리 주문 4건을 모두 확인했고 쓰기 차단 시 예상한 직접 요청 HTTP 503은 한 건이었다. 양방향 전환 중 받아 둔 별도 HTTP 202는 각각 목적지와 원본에서 정확히 한 행으로 처리됐다. 첫 전환 뒤 목적지에서 확인한 주문은 원복 뒤에도 같은 영수증으로 조회됐다. 양쪽의 HAProxy 재기동 뒤 경로와 실제 업무 응답을 확인했고 AWS 시험 자원을 회수했다.

원문은 `local-dev-records/sova-dec15-production-BxRjzDff/aws-double-patched-failback.Qoz8rz`에 있다. 실행·업무·AWS 정리 기록 SHA-256은 각각 `5d63f611b3b21d00a9b24f5e9ca0d80430c071db19d52bd7a485606b1bff4ca9`, `35c49f355b06499c4f51eb17e730fe6c4a0ac0a20e0ad1f9bf0ff3c18f2008f8`, `b20d80918862d49388657bd00a684326f364bd7f37073be96d81e85f5e30691a`다.

### 125ms 주문 도착 간격에서 접수 연결 예열 비교

`789af4d`에서 독립 TLS PostgreSQL 세 개, 외부 HTTP 클라이언트 프로세스 두 개, 일괄 상태 조회, 네 차례 순차 실행을 사용했다. 각 실행에서 예정 주문 720건을 첫 시도에 접수했고, 주문·금액·영수증을 모두 대조했다. 예열은 작업자 두 곳의 DB 연결·상태를 미리 확인하는 시험 선택지다.

| 실행 | 첫 접수 최장 | 쓰기 정지 | 최종 영수증 최장 |
|---|---:|---:|---:|
| 기본 A | 69.37ms | 358.73ms | 3.10초 |
| 예열 A | 48.91ms | 401.78ms | 3.10초 |
| 예열 B | 64.36ms | 465.28ms | 3.12초 |
| 기본 B | 48.69ms | 368.45ms | 3.11초 |

모두 이 시험의 125ms 도착 일정, 5초 쓰기 정지, 15초 업무 완료 기준을 충족했다. 네 실행에서 예열 효과가 일관되지 않아 기본 동작을 그대로 사용했다. 부하가 달랐던 이전 측정이나 실제 고객 네트워크의 결과로 확대하지 않았다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/intake-calibration.6TVJRE`에 있다. 기본 A·예열 A·예열 B·기본 B 실행 SHA-256은 각각 `ff0b2008ca04bd1168a20f17f81471587eae6bad7c2b609c6d3c1f51c23f8d90`, `db4ea9e3d6306ccd98d41634041cbbb7d3546f742c4d8ba9ef62c213bb9bba5f`, `1362ff7497d12d0d5880141e04522cc06ea441cd557451cc5e361bad5e443d3b`, `48d76238f0c2dfacf10d6a815f40c9b28793adcfc9c6b26606826a208c9d38a4`다.

### 두 배 도착률에서 업무 정합성과 전송 시간

`c24ad56`에서 62.5ms 간격으로 1,440건씩 두 차례 실행했다. 두 실행 모두 1,440건을 최초 시도에 접수했고, 확정된 주문·금액·영수증이 모두 일치했다. 쓰기 정지는 각각 460.82ms와 283.83ms였고 최종 영수증은 최대 3.14초와 2.07초였다.

첫 번째 실행은 1,437건이 예정 구간 안에 전송됐고 3건이 늦었다. 그 3건에는 새 TCP 연결 시작이 관측되지 않았다. 최대 작업 시작 지연은 109.83ms였다. 두 번째 실행은 전송 1,440건이 모두 예정 구간 안이었다. 따라서 전체 시간 기준은 두 번째만 충족했다. 첫 실행에서 작업 시작 지연이 어느 단계에서 발생했는지는 미확정이다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/double-rate.0slOdE`의 실행 SHA-256은 순서대로 `4ca047f879c26a95dfbeab99e61eb918762cef6edaf4082896a734095a9b2f26`, `2240eece113c7434de6f87d19562759c20318c28c5fdcdfb9e3157e128b2eb37`이다.

### 기기 시계가 다른 워크로드 지도

`ee82a40`의 실제 Chromium에서 콘솔의 시각을 60초 앞당긴 뒤 계획의 워크로드 API를 다시 읽었다. Linux VM의 앱과 PostgreSQL을 사용하는 새 계획으로 이전했고, TLS 상태 관측에 근거해 해당 앱 노드가 정상을 표시했다. 수신 요청 시작부터 흐른 단조 시계 시간을 서버의 관측 시각에 더해 신선도를 판단한다. 같은 응답을 여러 번 받아도 최초 기준을 유지하며 더 오래된 응답은 현재 상태에 반영하지 않는다. 현행 지도 단위 시험을 포함한 콘솔 130개와 운영 빌드가 통과했다.

실제 브라우저 보고서는 `local-dev-records/sova-dec15-production-BxRjzDff/map-clock-browser.ugOz0J/browser-complete/run.json`이며 SHA-256은 `2160d64f037a804d17227ca216e081f5d5a5a2a26be129617091f4bfd90ab22f`다.

후속 개인 GCP 시험에서는 목적지 HTTP 응답과 업무 영수증을 확인한 뒤 브라우저 관측 검증에서 실패했다. 첫 실행은 시계를 앞당겼을 때 처음 로그인한 사용자의 토큰이 만료됐다. 새 감사자 세션을 사용한 다음 실행에서는 실제 지도 API가 목적지 정상 상태를 반환했지만, 같은 화면의 실행 원장이 기기 시계로 만료를 판정해 지도까지 사라졌다. 두 실행의 클라우드 자원 회수를 확인했다.

`3044d11`에서는 인증된 실행 상태 조회도 서버 시각과 요청에 걸린 단조 시간으로 유효기간을 판단한다. 같은 관측의 반복 수신이나 더 오래된 응답으로 유효기간을 늘리지 않는다. 인증 자체의 세션 만료는 기존 규칙을 적용한다. 전체 콘솔 시험 133개와 타입·빌드·서식 검사가 통과했다.

`017c6dd`의 고정 콘솔로 실제 Chromium·Keycloak·독립 Linux 앱·TLS PostgreSQL 사용자 흐름을 다시 시험했다. 요청자와 승인자의 별도 PKCE 로그인, 자기 승인 403, 새 감사자 로그인 뒤 기기 시계가 60초 앞선 상태의 목적지 워크로드 지도와 `HANDOFF_COMPLETE` 표시를 확인했다. 주문 세 건을 대조했고 쓰기 차단 구간에는 예정된 HTTP 503 한 건이 있었다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/map-status-clock.Aj5wue`의 실행 SHA-256은 `540d084222e076ec4679c58cae47190f6c08c4821b763e7096e097eb7d387b19`, 업무 보고서 SHA-256은 `076a15de08cd5ac693a64aeb889b723914f11104cc357c3a85cfae4eac60a089`다.

### 실제 Compute Engine에서의 이전과 별도 승인 복귀

`aeb79a2`에서 개인 서울 Compute Engine의 앱과 PostgreSQL을 출발지로 두고, 별도 ARM64 Linux 앱·PostgreSQL을 목적지로 사용했다. 실제 브라우저의 두 사용자가 승인했고, 온프렘에서 확정된 주문을 GCP 복귀 뒤 같은 TLS 진입점에서 조회했다. 두 방향의 쓰기 차단 중 각각 접수한 주문은 경로 전환 뒤 해당 DB에 한 건씩 확정됐다. 직접 주문 경로의 논리 요청 네 건이 모두 확정됐고 쓰기 차단 구간의 HTTP 503 한 건이 있었다. HAProxy의 목적지·출발지 재시작 뒤에도 경로를 확인했다.

앞선 복귀 시험은 시험기가 원본 쓰기 차단 이후의 복사 확인을 20초까지만 기다려 멈췄다. 재실행에서는 물리 경로의 관측 기한을 따로 두고 복사 확인과 원복 검증을 마쳤다. 제품 전환 기한과 운영 자격 규칙은 그대로 적용했다. 소유 VM·디스크·네트워크 회수를 확인했다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/gcp-browser-return.2ZCKLN`의 실행 SHA-256은 `f167cef7a38741a2dba59f5b00d64aa3c0abbddad5aa28f785c1704e89148833`, 업무 보고서 SHA-256은 `62aca8d3dfd20e8e7d18224bfd9cd487c54101bffe5d649d524714157d1ca019`다.

이어 `0afaf01`의 콘솔로 별도 Compute Engine 정상 이전을 통과했다. 새 감사자 세션에서 기기 시계를 60초 앞당겨도 실제 목적지의 정상 워크로드와 `HANDOFF_COMPLETE`가 함께 표시됐다. 독립 승인, 자기 승인 403, 실제 HAProxy 재시작, 주문 세 건 대조와 클라우드 자원 회수를 확인했다. 직접 주문에는 예정된 쓰기 차단 응답 한 건이 있었다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/gcp-clock-route.SoUE6j`의 실행 SHA-256은 `4f8681fbd13433d32408d7a677e87269c923d3824d84f27875a7a281d5f27ce6`, 업무 보고서 SHA-256은 `81be1ef52015f0444f230de2107a99a81c0a7e60662af32f0da8e5a62262cf54`다.

`095a885`에서는 별도 로컬 Linux와 독립 TLS PostgreSQL에서 쓰기 차단 도중 주문 접수 경로에 여덟 건을 처음 제출해 모두 HTTP 202를 받았다. 차단 중에는 어느 쪽 업무 DB에도 해당 주문이 없었고 전환 후 목적지에 주문·처리 기록·영수증이 각각 한 건씩 생겼다. 최초 접수 최대 24.492ms, 최초 제출부터 확정 조회까지 최대 3.919초였다. 직접 주문 경로의 HTTP 503 시험은 별도로 수행했다. 원문 `local-dev-records/sova-dec15-production-BxRjzDff/map-durable-batch.qjJQFg`의 실행 SHA-256은 `37dbd3e6287c5c2a67fc39f3e3960eae60fd48ebaa7b91ccb2d00cd6f7ce74ad`, 업무 보고서 SHA-256은 `0976905a40482d5032e5d29f7ff587c7493475d7459cfce5ac100413ddf568d6`다.

### 로컬 브라우저에서 쓰기 정지와 복귀 확인

`fc0213d`의 실제 Chromium에서 별도 Keycloak 사용자가 이전과 복귀를 승인했다. TLS PostgreSQL 세 대와 HAProxy를 독립 프로세스로 실행했다. 정상 이전에서 쓰기 차단 중 접수한 주문 여덟 건이 목적지에서 각각 한 번씩 확정됐다. 최대 최초 접수 시간은 약 68ms, 최대 확정 확인 시간은 약 2.98초였다. 복귀 시험에서는 목적지에서 확정한 주문과 복귀 중에 접수한 신규 주문을 모두 출발지에서 확인했다. 두 시험에서 DB 종료와 파일 회수도 확인했다.

시험기의 단조 시계로 쓰기 정지 시작부터 독립 실행 경로를 확인할 때까지를 측정했다. 정상 이전은 2.199초, 복귀 시험의 목적지 전환과 출발지 복귀는 각각 1.631초, 1.581초였다. 측정에는 시험용 중간 확인이 포함된다. 직접 주문 경로는 각 시험의 쓰기 차단 중 HTTP 503을 한 번 반환했다. 고객 운영 부하의 쓰기 중단 약속은 이 자료로 판정하지 않는다. 정상 이전 실행과 업무 보고서 SHA-256은 `92a4fc3dfa82b624e495097b75fb3bf6216b67d22d84e25bd1ffb8e71ec77d4a`, `4316cb836cb76e32951dbf6a2e54e88264a7d807c66a4bf80d6d744689f614fb`다. 복귀의 두 SHA-256은 `5bbcc4957208653bca9ed2005f8b8e947d72627fec75cc3c50db6d7691607984`, `2b57a28d1bdfff864db30f4db2e7f930d5b4cbb740321b709d73709fef433eb9`다.

실행 결과 불명은 `80a1437`로 따로 검증했다. 복사 적용 직후 작업자를 종료하고 후속 작업자를 띄웠다. 콘솔은 보안 보류를 표시했고 후속 작업자는 복사나 쓰기를 다시 실행하지 않았다. 기존 주문은 남았고 새 주문은 접수 상태에 머물렀다. 원본 HAProxy 경로의 재시작 확인과 독립 DB 조회까지 수행했다. 실행과 업무 보고서 SHA-256은 `ef45e24d9b5effb67464e3f80184a28beefad3d4107db9bff44f471b446ae0b2`, `8e5cec275e4712ff5f5451f536f916573da44b886369994d9847347c09b9e5aa`다.
