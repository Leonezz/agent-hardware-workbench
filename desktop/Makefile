# Native macOS build and test targets. No system-wide installation.
.DEFAULT_GOAL := help
CARGO ?= cargo
JOBS ?= 4
CARGO_TARGET_DIR ?= target
export CARGO_TARGET_DIR
PROFILE ?= dev
BIN := $(CARGO_TARGET_DIR)/$(if $(filter dev,$(PROFILE)),debug,$(PROFILE))
OUT ?= dist
SHOTS ?= artifacts
BUILD = $(CARGO) build --locked --profile $(PROFILE) -j $(JOBS)
.PHONY: help run build test lint smoke snapshots app release-app

help:
	@printf '%s\n' \
	  'make run          打开桌面端，默认四节点离线模拟' \
	  'make build        编译调试版 g1ctl 与 G1 Studio' \
	  'make test         不连接外设的单元测试、真实伪终端与完整升级测试' \
	  'make lint         格式和 Clippy 检查' \
	  'make smoke        隐藏的原生窗口启动检查，无需录屏权限' \
	  'make snapshots    无窗口 Metal 渲染，输出到 artifacts/' \
	  'make app          本地 ad-hoc 签名的 macOS 应用和 CLI，输出到 dist/' \
	  'make release-app  生成优化版应用和 CLI，签名后运行隐藏窗口自检' \
	  'cargo run -p g1ctl -- --help' \
	  'cargo run -p g1ctl -- ota 2 --demo --confirm' \
	  'cargo run -p g1ctl -- ota 2 --demo --rollback' \
	  'cargo run -p g1-studio -- --serial /dev/cu.usbmodemG1 --public-key release.pub'

run:
	$(CARGO) run --locked -j $(JOBS) -p g1-studio

build:
	$(BUILD) -p g1ctl -p g1-studio

test:
	$(CARGO) test --locked -j $(JOBS) --workspace

lint:
	$(CARGO) fmt --check
	$(CARGO) clippy --locked -j $(JOBS) --workspace --all-targets --features snapshot -- -D warnings

smoke: build
	"$(BIN)/g1-studio" --smoke

snapshots:
	$(BUILD) -p g1-studio --features snapshot
	mkdir -p "$(SHOTS)"
	@set -e; for scene in topology guides placement transfer trial; do \
	  "$(BIN)/g1-studio" --scene "$$scene" --snapshot "$(SHOTS)/g1-$$scene.png"; \
	done

release-app:
	$(MAKE) PROFILE=release app
	"$(OUT)/G1 Studio.app/Contents/MacOS/g1-studio" --smoke

# Local developer package. Uses Apple's iconutil, plutil and codesign.
app: build
	@set -eu; \
	base="$(OUT)/G1 Studio.app/Contents"; icons="$(CARGO_TARGET_DIR)/studio.iconset"; \
	mkdir -p "$$base/MacOS" "$$base/Resources" "$$icons"; \
	cp "$(BIN)/g1-studio" "$$base/MacOS/g1-studio"; \
	cp "$(BIN)/g1ctl" "$(OUT)/g1ctl"; \
	for dim in 16 32 128 256 512; do \
	  for factor in 1 2; do \
	    n=$$((dim*factor)); suffix=''; if [ "$$factor" -eq 2 ]; then suffix='@2x'; fi; \
	    image=$$(printf '%s/icon_%sx%s%s.png' "$$icons" "$$dim" "$$dim" "$$suffix"); \
	    if command -v rsvg-convert >/dev/null; then \
	      rsvg-convert -w "$$n" -h "$$n" -o "$$image" studio/icon.svg; \
	    else \
	      sips -s format png -z "$$n" "$$n" studio/icon.svg --out "$$image" >/dev/null; \
	    fi; \
	  done; \
	done; \
	iconutil -c icns "$$icons" -o "$$base/Resources/G1.icns"; \
	plist="$$base/Info.plist"; plutil -create xml1 "$$plist"; \
	plutil -insert CFBundleIdentifier -string local.g1.studio "$$plist"; \
	plutil -insert CFBundleName -string "G1 Studio" "$$plist"; \
	plutil -insert CFBundleExecutable -string g1-studio "$$plist"; \
	plutil -insert CFBundlePackageType -string APPL "$$plist"; \
	plutil -insert CFBundleShortVersionString -string 0.1.0 "$$plist"; \
	plutil -insert CFBundleVersion -string 1 "$$plist"; \
	plutil -insert CFBundleIconFile -string G1 "$$plist"; \
	plutil -insert NSHighResolutionCapable -bool YES "$$plist"; \
	plutil -lint "$$plist"; \
	codesign --force --sign - "$(OUT)/G1 Studio.app"; \
	codesign --verify --strict "$(OUT)/G1 Studio.app"
