# 행사 참가자 안내: Azure Portal에서 JupyterLab 시작하기

아래는 Hans-on-Lab 구독의 예시 화면입니다. 계정과 리소스 식별 정보는 보이지 않도록 가렸습니다. 실습할 때는 본인 화면에 표시된 값을 사용하세요.

## 1. Azure Portal에서 배정 VM 찾기

1. [Azure Portal](https://portal.azure.com)에 접속해 **오늘 지급받은 Azure 계정**으로 로그인합니다.
2. 포털 검색창에서 **가상 머신(Virtual machines)** 을 엽니다. 구독 필터에서 **배정된 구독**을 선택하고 운영진이 안내한 VM을 엽니다.

   ![Azure Portal 가상 머신 목록에서 배정 VM 행을 강조한 화면](assets/event-participant/portal-vm-list.png)

3. VM의 **개요(Overview)**에서 **Primary NIC public IP** 또는 **공용 IP 주소(Public IP address)**의 숫자 링크를 엽니다.

   ![VM 개요에서 Primary NIC public IP 링크를 강조한 화면](assets/event-participant/portal-public-ip.png)

4. 공용 IP 리소스의 **개요(Overview) → DNS 이름(DNS name)** 값을 복사합니다. **구성(Configuration)** 화면이 먼저 열리면 왼쪽 메뉴에서 **개요**로 이동합니다.

   ![공용 IP 리소스 개요에서 DNS 이름 항목을 강조한 화면](assets/event-participant/portal-public-dns.png)

VM이나 공용 IP 리소스가 보이지 않으면 계정, 디렉터리, 구독 필터가 맞는지 확인하세요. 그래도 보이지 않으면 운영진에게 알려 주세요. 참가자가 리소스를 새로 만들거나 권한을 변경하지 않습니다.

## 2. JupyterLab 열기

1. 브라우저 새 탭에 `https://<복사한-DNS-이름>/lab`을 입력합니다. 공용 IP 리소스에 표시된 숫자 IP 대신 **DNS 이름**을 사용해야 HTTPS 인증서가 일치합니다. 인증서 경고가 표시되면 무시하지 말고 운영진에게 알려 주세요.
2. 운영진이 안내한 **JupyterLab 비밀번호**를 입력합니다. Azure 계정 비밀번호와는 별도입니다.

   ![JupyterLab 로그인 화면에서 빈 비밀번호 입력란을 강조한 모습](assets/event-participant/jupyter-login.png)

3. **File → New → Terminal**을 선택하거나 **Launcher**의 **Terminal**을 엽니다. 이 터미널은 VM에서 실행되므로 로컬 SSH가 필요하지 않습니다. SSH를 사용하려면 [Windows·Mac SSH 안내](ssh-client.md)를 따르세요.

   ![JupyterLab Launcher에서 Terminal 카드와 왼쪽 파일 탐색기의 labs 폴더를 강조한 화면](assets/event-participant/jupyter-workspace.png)

## 3. 터미널에서 Azure 로그인

Azure Portal에 로그인했더라도 VM 터미널에서는 다시 로그인해야 합니다. 아래 명령을 순서대로 실행합니다.

```bash
cd ~/workshop
az login --use-device-code
az account set --subscription "<배정된-구독-ID>"
```

`az login`이 안내하는 주소를 열어 표시된 코드를 직접 입력하고, Portal에서 사용한 것과 같은 지급 계정으로 로그인합니다. 로그인 코드, 비밀번호, `.env` 내용은 화면 공유나 채팅에 올리지 마세요. `.env`는 운영자가 준비했으므로 편집하지 않습니다.

## 4. 노트북 실행

JupyterLab의 왼쪽 파일 탐색기에서 `labs` 폴더를 열고 다음 순서로 진행합니다. 커널 선택 창이 뜨면 Python 커널을 선택하고, 각 노트북의 셀을 위에서부터 실행합니다.

1. [Part 1: Foundry IQ](../labs/01-foundry-iq/part1-standard-foundry-iq-kb.ipynb)
2. [Part 2: Web IQ](../labs/02-web-iq/part2-search-mcp-kb.ipynb)
3. [Part 3: Fabric IQ](../labs/03-fabric-iq/part3-fabric-iq-to-kb.ipynb)
4. [Part 5: Foundry IQ + Fabric IQ + Web IQ](../labs/05-combined-iq/part5-except-workiq-kb.ipynb)

Part 3과 Part 5에서 Fabric 로그인이 표시되면 안내를 따릅니다. 정상 진행 중에는 선택적 복구 셀을 실행하지 않습니다. Work IQ를 사용하는 Part 4와 Part 6은 행사에서 건너뜁니다.

## 5. 실습 종료

노트북을 저장하고 VM 터미널에서 `az logout`과 `exit`를 실행한 뒤 브라우저 탭을 닫습니다. 실습 인프라는 운영자가 정리합니다.
