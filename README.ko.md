# SingSingAI Studio · Arduino

[English](README.md) · **한국어**

아두이노로 만들고 싶은 동작을 대화로 설명하면 SingSingAI Studio가 선택한 보드에 맞춰 스케치를 작성합니다. Windows PC에서 변경 내용을 확인하고 코드를 컴파일한 뒤 보드에 업로드할 수 있습니다. AI는 로컬 모델이나 사용자가 연결한 API로 실행하며, 화면 언어는 한국어·영어·중국어 간체를 지원합니다.

[Windows x64 설치본 다운로드](https://github.com/munjjac/SingSingAI-Studio-Arduino/releases/download/v0.4.0-preview.4/SingSingAI-Studio-Arduino-0.4.0-preview.4-Windows-x64-Setup.exe) · [릴리스 노트와 체크섬](https://github.com/munjjac/SingSingAI-Studio-Arduino/releases/tag/v0.4.0-preview.4)

![영어로 설정한 Arduino 작업 화면. 왼쪽은 Uno R3용 LED 스케치이고 오른쪽은 생성 요청과 컴파일 통과 결과](packaging/github/images/workbench-en.png)

오른쪽에서 “내장 LED를 250ms 켜고 750ms 꺼 줘”라고 요청했습니다. 왼쪽은 로컬 7B 모델이 작성하고 Arduino Uno R3용으로 컴파일한 스케치입니다. **변경 보기**로 수정 내용을 비교하고, **코드 버전**에서 이전 스케치를 복원할 수 있습니다.

## 첫 스케치 실행하기

1. Windows x64에서 릴리스의 **Setup.exe**를 실행합니다. preview.4 설치 파일은 약 2.87MB입니다. 설치 중 인터넷을 통해 앱 전용 Python, 로컬 AI 실행기와 필요한 Windows 구성 요소를 준비합니다. 호환 NVIDIA 환경에서는 GPU 가속 파일(약 750MB)도 받습니다.
2. **SingSingAI Studio (Arduino)**를 엽니다. **보드 관리**에서 필요한 패키지를 설치하고 상단에서 사용할 보드를 선택합니다. Arduino Uno R3, ESP32 등을 지원합니다.
3. 채팅 입력창 옆 톱니바퀴로 **AI 연결 설정**을 엽니다. **로컬 모델**을 선택해 모델을 받거나 **API**를 선택해 제공사를 연결합니다.
4. 채팅에 핀 번호, 연결한 장치, 원하는 동작을 입력한 뒤 스케치와 컴파일 결과를 확인합니다. 보드 연결 전에도 컴파일할 수 있습니다. 실물 보드에서 실행하려면 USB를 연결하고 포트를 선택한 뒤 **업로드**를 누릅니다.

## GPU별 로컬 모델 선택과 다운로드

**AI 연결 설정 → 로컬 모델 → 모델 다운로드·관리**에서 **이 PC에 권장** 표시를 확인하고 **다운로드**를 누르세요. 앱이 Hugging Face의 공식 Qwen 저장소에서 선택한 모델을 받습니다. 중단된 다운로드는 **이어받기**로 계속할 수 있습니다. SHA-256 검증이 끝나면 **적용**을 눌러 직접 선택하거나 **자동 선택**으로 설치된 호환 모델 중 가장 큰 모델을 사용하세요.

| CPU 또는 호환 NVIDIA GPU 한 장의 전용 메모리 | 추천 Qwen2.5-Coder 모델 | 다운로드 용량 |
|---|---|---|
| CPU 또는 4GB급 이상 ~ 8GB급 미만 | 1.5B · 실험용 | 1.12GB |
| 8GB급 이상 ~ 12GB급 미만 | 7B | 4.68GB |
| 12GB급 이상 ~ 24GB급 미만 | 14B · 실험용 | 8.99GB |
| 24GB급 이상 | 32B · 실험용 | 19.85GB |

설치본과 소스 ZIP에는 모델 가중치가 들어 있지 않습니다. 한 번 받은 모델은 프로젝트 간 공유되며 오프라인에서도 실행할 수 있습니다. 7B는 RTX 4060 Laptop 8GB에서 Arduino 코드 생성을 확인했습니다. 14B와 32B는 다운로드 경로와 GPU별 추천 동작을 확인했고 해당 등급의 실물 GPU에서의 생성 시험은 남아 있습니다.

![영어 모델 보관함. 8GB GPU에서 자동 선택된 7B와 14B의 다운로드 용량 및 12GB 메모리 요건](packaging/github/images/models-en.png)

## AI 제공사 연결하기

**AI 연결 설정 → API**에서 OpenAI, DeepSeek 또는 호환 서버를 선택합니다. 필요한 API 키를 입력하고 모델을 고른 뒤 설정을 저장합니다. API 모드는 요청 처리에 필요한 코드와 대화를 해당 제공사로 보냅니다. 키는 프로젝트 파일과 별도로 저장합니다. API를 사용할 때는 로컬 모델 다운로드를 건너뛸 수 있습니다.

<details>
<summary>영어 API 연결 화면 보기</summary>

![영어 AI 연결 설정. OpenAI를 선택한 상태의 빈 API 키 입력란과 모델 선택란](packaging/github/images/connection-en.png)

</details>

## 소스에서 실행하기

Windows x64에 Python 3.13과 WebView2를 설치한 뒤 저장소 폴더에서 실행하세요.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-ui.txt
.\.venv\Scripts\python.exe scripts\bootstrap_runtime.py --desktop --workers 12
.\.venv\Scripts\python.exe desktop.py --project .
```

온라인 설치본을 다시 빌드하려면 Inno Setup 6 이상을 설치한 뒤 `python packaging/github/build_release.py`를 실행하세요. 결과는 `dist/github`에 생성됩니다.

## 프로젝트와 라이선스

이 저장소는 Arduino 에디션을 개발합니다. MicroPython 에디션은 별도로 계획하고 있습니다. Studio에서 직접 작성한 소스에는 MIT 라이선스를 적용합니다. [MIT 라이선스](LICENSE) · [Bootstrap Icons 고지](web/icons/LICENSE.txt) · [SingSingAI](https://singsingai.org)
