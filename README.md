# SingSingAI Studio · Arduino

Arduino Uno R3와 ESP32 등에서 사용할 스케치를 한국어·영어·중국어로 요청하고, 코드를 확인한 뒤 컴파일하거나 USB로 업로드하는 Windows 데스크톱 앱입니다. AI 연결에서는 로컬 모델, OpenAI, DeepSeek 또는 호환 API를 선택할 수 있습니다.

## Windows에 설치하기

1. [Arduino 에디션 릴리스](https://github.com/munjjac/SingSingAI-Studio-Arduino/releases)에서 Windows x64용 `Setup.exe`를 받아 실행하세요. v0.4.0-preview.4 설치 파일은 약 2.87MB입니다. 소스 ZIP과 설치본 모두 모델 가중치를 제외해 설치 후 필요한 모델만 받을 수 있습니다.
2. 설치 프로그램이 인터넷에서 앱 전용 Python, 로컬 AI 실행기, 필요한 Windows 구성 요소(WebView2와 Visual C++)를 준비합니다. 호환 NVIDIA 환경에서는 GPU 가속 파일(약 750MB)도 받습니다. 설치를 마치면 시작 메뉴에서 **SingSingAI Studio (Arduino)** 를 엽니다.
3. **보드 관리**에서 Uno R3용 Arduino AVR Boards 또는 ESP32용 패키지를 설치하고 사용할 보드를 선택하세요. USB로 업로드하려면 해당 보드의 포트도 선택하세요.

## GPU별 추천 로컬 모델

모델 보관함은 호환 NVIDIA GPU 한 장의 전용 메모리(VRAM)를 확인해 추천 모델을 맨 위에 표시합니다. 아래 크기는 Qwen2.5-Coder Instruct Q4_K_M 모델 하나를 받을 때의 다운로드 용량입니다.

| 실행 환경 | 권장 모델 | 다운로드 크기 |
|---|---|---|
| CPU 또는 4GB급 이상 ~ 8GB급 미만 GPU | 1.5B · 실험용 | 약 1.12GB |
| 8GB급 이상 ~ 12GB급 미만 GPU | 7B | 약 4.68GB |
| 12GB급 이상 ~ 24GB급 미만 GPU | 14B · 실험용 | 약 8.99GB |
| 24GB급 이상 GPU | 32B · 실험용 | 약 19.85GB |

RTX 4060 Laptop 8GB에서는 7B로 Arduino PWM 코드 생성을 확인했습니다. 14B와 32B는 다운로드 경로와 GPU별 추천 동작을 검증했고, 해당 등급의 실물 GPU에서의 생성 시험은 남아 있습니다. 다른 프로그램이 VRAM을 많이 쓰면 더 작은 모델을 선택하세요.

## 앱에서 모델 다운로드하기

1. **AI 연결 설정 → 로컬 모델 → 모델 다운로드·관리**를 엽니다.
2. **이 PC에 권장** 표시와 파일 크기를 확인하고 원하는 모델에서 **다운로드**를 누르세요. 앱이 Hugging Face의 공식 Qwen 저장소에서 해당 파일을 받습니다. 다운로드를 중단했다면 **이어받기**로 계속할 수 있습니다.
3. 다운로드와 SHA-256 검증이 끝나면 **적용**을 눌러 현재 프로젝트에 지정하세요. **자동 선택**을 사용하면 설치한 모델 중 이 PC에서 실행할 수 있는 가장 큰 모델을 고릅니다. 한 번 받은 모델은 여러 프로젝트에서 공유하며 오프라인에서도 실행할 수 있습니다.

클라우드 AI를 사용하려면 **AI 연결 설정 → API**에서 제공사·모델·키를 입력하세요. 이 경우 로컬 모델 다운로드를 건너뛸 수 있습니다.

## 소스에서 실행

Windows x64와 Python 3.13, WebView2 환경에서 다음 명령을 실행하세요.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-ui.txt
.\.venv\Scripts\python.exe scripts\bootstrap_runtime.py --desktop --workers 12
.\.venv\Scripts\python.exe desktop.py --project .
```

Windows 온라인 설치본을 다시 빌드하려면 Inno Setup 6 이상과 Python을 준비한 뒤 `python packaging/github/build_release.py`를 실행하세요. 결과는 `dist/github` 아래에 생성됩니다.

## 개발 계획 및 라이선스

이 저장소에서는 Arduino 에디션을 개발합니다. 다음 에디션으로 MicroPython을 계획하고 있습니다.

Studio에서 직접 작성한 소스는 MIT 라이선스로 제공합니다. 아이콘의 저작권 및 라이선스는 [Bootstrap Icons 고지](web/icons/LICENSE.txt)에 있습니다. [Studio 라이선스](LICENSE) · [SingSingAI](https://singsingai.org)
