# 행사 실습 안내

- GitHub 계정 없이 개인 VM에서 **Part 1 → 2 → 3 → 5**를 진행합니다. Work IQ는 제외합니다.

## 운영자: 행사 전 준비

- 대상 구독의 배포·역할 할당 권한과 Fabric 사용 권한을 준비합니다. Global Admin 역할만으로 Azure 구독 권한이 생기지는 않습니다.
- 행사 실행 자료는 모두 `local-only/event-config/`에서 관리합니다.

  ```text
  local-only/event-config/
  ├─ hol-subscriptions.json          # 직접 작성: HoL 구독리스트
  ├─ shared-password.txt             # 직접 작성: 공통 SSH·JupyterLab 비밀번호
  └─ keys/                           # 직접 생성: Web IQ 키 보관 폴더
     └─ web-iq-keys.json              # 직접 작성: 구독별 Web IQ 키를 모은 JSON
  ```

  - `pilot1`, `pilot2`는 HoL 구독리스트의 `name` 예시입니다. `state/` 하위 파일은 해당 배포·검증 단계를 실행할 때 생성되며, `tools/`의 활성화 경로는 운영체제에 따라 다릅니다.
  - 작성 형식은 [HoL 구독리스트 예시](../infra/event/participants.example.json)를 참고합니다. 실제 구독 정보·비밀번호·키는 Git에 넣지 않습니다.
- 저장소 루트의 Bash에서 실행 환경을 준비합니다.

  ```bash
  python3 -m venv local-only/event-config/tools
  source local-only/event-config/tools/bin/activate
  python -m pip install -r infra/event/requirements.txt
  az login --use-device-code
  event() { python infra/event/deploy.py "$@"; }
  ```

- 아래 순서로 **구독당 RG 1개**에 배포합니다. SSH는 승인된 대역만 허용하며, 행사장 대역은 추후 전달받아 일괄 적용합니다.

  ```bash
  event validate
  event preflight
  event preview --ssh-source "<승인된-IP/CIDR>"
  event backend
  event vm --ssh-source "<승인된-IP/CIDR>"
  event configure --component data
  ```

- [Fabric 관리 포털](https://app.fabric.microsoft.com/admin-portal/capacities)에서 새 용량별 **Ontology 미리 보기**를 활성화하고 `event configure --component fabric`을 실행합니다.
- [Web IQ Portal](https://webiq.microsoft.ai/profiles)에서 구독별 **AppID와 API 키를 생성**합니다.
  - `event status`에서 배포된 `WEB_IQ_RESOURCE_ID`를 확인합니다. Azure Web IQ 리소스 자체는 `event backend`가 생성하므로 다시 만들지 않습니다.
  - Portal에서 해당 구독·리소스를 연결하고 AppID를 생성한 뒤 API 키를 발급합니다.
  - **운영자 PC**의 `local-only/event-config/keys/web-iq-keys.json` 한 파일에 키를 모아 작성합니다. JSON의 항목 이름은 HoL 구독리스트의 `name`과 일치해야 합니다.

    ```json
    {
      "subscription_1": "<해당 구독의 Web IQ 키>",
      "subscription_2": "<해당 구독의 Web IQ 키>"
    }
    ```

  - 위 항목 이름은 예시입니다. HoL 구독리스트의 `name`이 `pilot1`, `pilot2`라면 JSON도 그 이름으로 작성합니다. Linux·macOS에서는 키 파일 권한을 `chmod 600 local-only/event-config/keys/web-iq-keys.json`으로 제한합니다.
- 기본 Part 2 실습을 위해 [Web IQ Scopes](https://webiq.microsoft.ai/scopes)에서 각 AppID의 Billing account에 `ApprovedWorkshopSources`를 생성하고 `learn.microsoft.com`을 포함해 게시합니다. 반영 완료 후 검증하며, 다른 승인 목록을 쓰면 Part 2의 `SCOPE_NAME`·`APPROVED_SITES`도 맞춥니다. API 키로 Scope를 생성할 수는 없습니다.
- 키를 일괄 매핑하고 각 VM의 `.env`에 반영한 뒤 검증합니다. VM마다 직접 들어가 키를 편집하지 않습니다.

  ```bash
  event web-keys
  # 검토한 워크샵 소스의 전체 커밋 SHA를 지정합니다.
  event configure --component vm --source-commit "<검토한-전체-커밋-SHA>" \
    --password-file local-only/event-config/shared-password.txt
  event login
  event notebooks
  python -m playwright install chromium
  python infra/event/verify_vm.py --participant "<참가자>"
  ```

- VM에는 지정한 커밋의 실습 파일과 해당 참가자의 `.env`만 전송됩니다. 커밋하지 않은 변경이나 이전 준비 폴더의 파일은 전송되지 않습니다. 지정한 커밋의 VM 초기화 스크립트는 현재 배포 도구와 일치해야 합니다.

- 검증 중 표시되는 사용자 로그인을 완료하고, 브라우저 검증은 각 VM에 실행합니다. 참가자 계정이 없는 파일럿은 모든 `event` 명령에 `--operator-test`를 추가합니다.
- Ignite 비교는 기본 Lab 단계이며 추가 과금이 발생합니다. 행사 배포는 `gpt-5.4` 용량 200과 embedding 용량 30을 사용하므로 구독별 quota를 확보합니다. Part 1·2 검증은 추론·Scopes·Auto 비교까지 실행하고, Scope 게시 직후 전파 대기나 429가 남아 있으면 준비 완료로 간주하지 않습니다.
- 재배포 시 Web IQ 키를 새 리소스에 맞춰 다시 발급합니다.
- 참가자에게 **VM 주소, SSH 사용자 `workshop`, 공통 비밀번호, Azure 계정·구독, SSH 호스트 키 지문**을 별도 전달합니다.

## 참가자: 행사 당일

- [Windows·Mac SSH 안내](ssh-client.md)에 따라 `ssh workshop@<VM주소>`로 접속하고 최초 지문을 확인합니다. 로컬 SSH가 없으면 JupyterLab의 **File → New → Terminal**을 사용합니다.
- VM에서 환경 파일을 확인하고 지급받은 계정으로 로그인합니다. 키를 화면에 공유하지 않습니다.

  ```bash
  cd ~/workshop
  nano .env
  az login --use-device-code
  az account set --subscription "<배정된-구독-ID>"
  ```

- `https://<VM주소>/lab`에 **SSH와 같은 비밀번호**로 로그인하고 Python 커널을 선택합니다.
- [Part 1](../labs/01-foundry-iq/part1-standard-foundry-iq-kb.ipynb), [Part 2](../labs/02-web-iq/part2-search-mcp-kb.ipynb), [Part 3](../labs/03-fabric-iq/part3-fabric-iq-to-kb.ipynb), [Part 5](../labs/05-combined-iq/part5-except-workiq-kb.ipynb)를 실행합니다. Part 3·5의 Fabric 로그인도 완료합니다. 정상 실행 중에는 선택적 복구 셀을 실행하지 않습니다.
- 종료 시 저장하고 `az logout`과 `exit`를 실행합니다. 참가자는 인프라를 배포·삭제하거나 NSG를 수정하지 않습니다.

## 운영자: 행사 종료

- 필요한 참가자 작업을 보관한 뒤 **배포 때와 같은 HoL 구독리스트·상태 디렉터리**에서 삭제합니다.

  ```bash
  event status
  event destroy --confirm-owner "<표시된-owner>"
  ```

- 기록된 모든 행사 RG와 Fabric Workspace, 그 안의 VM·디스크·IP·Search·Foundry·Web IQ·Fabric 용량과 데이터가 삭제됐는지 확인합니다.
- Web IQ Portal의 AppID·키 연결과 운영자 PC의 비밀 파일을 별도 정리합니다. 리소스를 유지한다면 공통 비밀번호를 교체하거나 계정을 비활성화합니다.
