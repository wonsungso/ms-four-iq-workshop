# 참가자 안내: Azure Portal 에서 실습 시작하기

- 스크린샷의 계정과 리소스 정보는 가렸습니다. 실습에서는 본인 화면의 값을 사용하세요.

## 1. Azure Portal에서 배정 VM 찾기

- [Azure Portal](https://portal.azure.com)에 **지급받은 Azure 계정**으로 로그인합니다.
- **가상 머신(Virtual machines)** 을 검색하고, **배정된 구독**을 선택한 뒤 배정된 VM을 엽니다.

  ![Azure Portal 가상 머신 목록에서 배정 VM 행을 강조한 화면](assets/event-participant/portal-vm-list.png)

- VM **개요(Overview)** 에서 **Primary NIC public IP** 또는 **공용 IP 주소(Public IP address)** 링크를 엽니다.

  ![VM 개요에서 Primary NIC public IP 링크를 강조한 화면](assets/event-participant/portal-public-ip.png)

- 공용 IP 리소스의 **개요(Overview) → DNS 이름(DNS name)** 을 복사합니다. **구성(Configuration)** 이 먼저 열리면 **개요**로 이동합니다.

  <img src="assets/event-participant/portal-public-dns.png" alt="공용 IP 리소스 개요에서 DNS 이름 항목을 강조한 화면" width="850">

- 리소스가 보이지 않으면 **계정·디렉터리·구독 필터**를 확인하고, 그래도 보이지 않으면 스태프에게 알려 주세요.
- 리소스를 새로 만들거나 권한을 변경하지 마세요.

## 2. 실습을 위한 JupyterLab 열기

- 브라우저에서 `https://<DNS-이름>/lab`을 엽니다. **숫자 IP는 사용하지 않습니다.**
- 스태프가 안내한 **JupyterLab 비밀번호**를 입력합니다. Azure 계정 비밀번호와는 별도입니다.

  ![JupyterLab 로그인 화면에서 빈 비밀번호 입력란을 강조한 모습](assets/event-participant/jupyter-login.png)

- **File → New → Terminal** 또는 **Launcher → Terminal**을 엽니다. SSH는 선택 사항입니다. [Windows·Mac SSH 안내](ssh-client.md)를 참고하세요.

  <img src="assets/event-participant/jupyter-workspace.png" alt="JupyterLab Launcher에서 Terminal 카드를 강조한 화면" width="900">

## 3. 터미널에서 Azure 로그인

- Azure Portal과 별도로 VM 터미널에서 아래 명령을 실행합니다.

  ```bash
  cd ~/workshop
  az login --use-device-code
  az account set --subscription "<배정된-구독-ID>"
  ```

- `az login`에 표시된 주소에서 코드를 입력하고 **Portal과 같은 계정**으로 로그인합니다.
- 로그인 코드, 비밀번호, `.env` 내용을 공유하지 마세요. `.env`는 편집하지 않습니다.

## 4. 노트북 실행

- 왼쪽 파일 탐색기에서 **`labs`** 폴더를 엽니다.

  ![JupyterLab 왼쪽 파일 탐색기에서 labs 폴더를 강조한 화면](assets/event-participant/jupyter-labs-folder.png)

- **[Part 1: Foundry IQ](../labs/01-foundry-iq/part1-standard-foundry-iq-kb.ipynb) → [Part 2: Web IQ](../labs/02-web-iq/part2-search-mcp-kb.ipynb) → [Part 3: Fabric IQ](../labs/03-fabric-iq/part3-fabric-iq-to-kb.ipynb) → [Part 5: 종합 실습](../labs/05-combined-iq/part5-except-workiq-kb.ipynb)** 순으로 진행합니다.
- Work IQ를 사용하는 Part 4와 Part 6은 건너뜁니다.

  <img src="assets/event-participant/jupyter-lab-parts.png" alt="JupyterLab의 labs 폴더에서 01-foundry-iq가 선택된 화면" width="250"> <img src="assets/event-participant/jupyter-part1-notebook.png" alt="JupyterLab의 01-foundry-iq 폴더에서 Part 1 노트북이 선택된 화면" width="323">

- **Select Kernel** 창이 뜨면 드롭다운에서 **Python 3 (ipykernel)** 을 고르고 **Select**를 누릅니다.

  ![JupyterLab Select Kernel 창에서 커널 드롭다운과 Select 버튼을 강조한 화면](assets/event-participant/jupyter-select-kernel.png)

- 셀을 위에서부터 선택하고 도구 모음의 **▶ Run this cell and advance**를 눌러 실행합니다. 복구 셀은 문제가 있을 때만 실행합니다.

  ![JupyterLab 노트북 도구 모음에서 Run this cell and advance 버튼을 강조한 화면](assets/event-participant/jupyter-run-cell.png)

- 첫 코드 셀에 **실행 준비가 완료되었습니다.**가 표시되면 다음 코드 셀로 진행합니다.

- 버튼을 누르면 선택이 다음 셀로 이동합니다. 실행 상태는 **방금 실행한 코드 셀의 왼쪽 표시**를 확인하세요.

  | 표시 | 의미 |
  | --- | --- |
  | `[*]` | 실행 중이거나 실행 대기 중 |
  | `[3]`처럼 숫자 표시 | 실행 완료. 성공 여부는 셀 출력에서 확인 |
  | `[ ]` | 실행 번호 없음. 아직 실행하지 않았거나 실행 기록이 지워진 상태 |

- 로그인 오류가 나면 터미널에서 `az login --use-device-code`를 다시 실행한 후 재개하세요.

## 5. 실습 종료

- 노트북을 저장하고 터미널에서 `az logout` → `exit`를 실행한 뒤 브라우저 탭을 닫습니다.
- 실습 리소스는 스태프가 정리합니다.
