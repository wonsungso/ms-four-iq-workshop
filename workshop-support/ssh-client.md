# Windows·Mac SSH 접속

운영자가 전달한 **VM 주소, 사용자 이름(`workshop`), 공통 비밀번호, SSH 호스트 키 지문**을 준비합니다.

## Windows 10·11

1. 시작 메뉴에서 **PowerShell** 또는 **Windows Terminal**을 엽니다.
2. `ssh -V`를 실행합니다. 버전이 나오면 추가 설치가 필요 없습니다.
3. 명령을 찾을 수 없으면 **설정 → 선택적 기능 → 기능 추가**에서 **OpenSSH 클라이언트**를 설치합니다. 관리자 승인이 필요할 수 있습니다. **OpenSSH 서버**는 설치하지 않습니다.
4. 터미널을 새로 열고 접속합니다.

   ```powershell
   ssh workshop@<운영자가-전달한-VM주소>
   ```

관리자 PowerShell에서 설치할 수도 있습니다. 조직의 설치 정책을 먼저 확인하세요.

```powershell
Add-WindowsCapability -Online -Name OpenSSH.Client~~~~0.0.1.0
```

## Mac

1. `Command + Space`를 누르고 **Terminal**을 검색해 엽니다.
2. `ssh -V`로 기본 제공 OpenSSH를 확인합니다. 일반적으로 별도 설치가 필요 없습니다.
3. `ssh workshop@<운영자가-전달한-VM주소>`로 접속합니다.

## 접속과 종료

- 최초 접속 시 표시되는 지문을 운영자가 제공한 값과 비교한 뒤 일치할 때만 `yes`를 입력합니다.
- 비밀번호를 입력해도 화면에는 글자가 보이지 않습니다. 입력 후 Enter를 누릅니다.
- 접속 후 `cd ~/workshop`으로 이동합니다. 이후에는 [참가자 안내의 Azure 로그인](event-participant.md#3-터미널에서-azure-로그인) 단계부터 따릅니다.
- SSH를 종료하려면 `exit`를 입력합니다. JupyterLab은 계속 실행됩니다.
- 연결 시간 초과가 발생하면 운영자에게 VM 상태와 행사장 IP 대역 허용 여부를 확인받습니다. 참가자가 NSG를 직접 수정하지 않습니다. 인증 실패는 사용자 이름과 비밀번호를 확인합니다.
- 호스트 키 변경 경고가 나오면 검증을 끄거나 기록을 무조건 삭제하지 말고 운영자에게 재배포 여부와 새 지문을 확인합니다.

로컬 SSH 사용이 불가능하면 브라우저에서 개인 JupyterLab에 로그인하고 **File → New → Terminal**을 사용합니다. 이 터미널도 개인 VM의 같은 사용자 환경입니다.

[Windows OpenSSH 설치 공식 안내](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse)
