# The sandbox image for Flutter projects (SANDBOX_FLUTTER_IMAGE): the agents' `flutter test` and each version's
# `flutter build apk --release` run in it WITHOUT network, so everything they need is fetched here, once, when the
# image is built: the Flutter and Android SDKs (from the base image), the packages agents may use (app/services/stacks.py
# FLUTTER_PACKAGES, phone features included) and Gradle with the Android build dependencies (by building throwaway
# apps). One image serves every Flutter project of the platform.
#
#   docker build -t ai-team-flutter-sandbox:2 docker/flutter-sandbox
#
# Two stages keep it small: the first fetches everything (its size does not matter), the second is a plain Ubuntu
# with only what tests and release builds need, copied once and already owned by the sandbox user. Left out: the
# Android emulator, the GUI and Ruby toolchains of the base image, debug-build dependencies (the platform builds
# release APKs only) and Gradle's transform cache (derived from the downloaded libraries; Gradle remakes it offline
# in the first build of a container).
#
# The sandbox runs it as user 10001 with no network; its root filesystem is writable (Flutter and Gradle write
# caches and lock files there) but every container is thrown away after one command.

# --- stage 1: fetch everything -------------------------------------------------------------------------------------
FROM ghcr.io/cirruslabs/flutter:stable AS fetch

ENV HOME=/home/sandbox \
    PUB_CACHE=/home/sandbox/.pub-cache \
    GRADLE_USER_HOME=/home/sandbox/.gradle \
    FLUTTER_SUPPRESS_ANALYTICS=true \
    CI=true

# (as root, so the SDKs are not copied again by a change of owner: the final stage copies them once, already owned by
# the sandbox user)
RUN mkdir -p /home/sandbox
WORKDIR /home/sandbox

# packages and Android build dependencies, fetched once by a throwaway app that uses them
RUN git config --global --add safe.directory '*' \
 && flutter config --no-analytics --no-cli-animations \
 && dart --disable-analytics \
 && flutter precache --android \
 && flutter create --org dev.aiteam --project-name warmup --platforms android warmup \
 && cd warmup \
 && flutter pub add 'flutter_localizations:{"sdk":"flutter"}' \
 && flutter pub add intl sqflite sqflite_common_ffi path path_provider shared_preferences provider uuid collection \
 && flutter pub add --dev flutter_lints \
 && flutter test \
 && flutter build apk --release \
 && cd .. && rm -rf warmup

# phone features (camera, barcode, text recognition, location, permissions, files): their packages and Android
# dependencies, fetched by a second throwaway app (permission_handler 11: version 12 needs Android 37, which this
# Flutter's Android Gradle plugin does not support yet)
RUN flutter create --org dev.aiteam --project-name warmup2 --platforms android warmup2 \
 && cd warmup2 \
 && sed -i 's/minSdk = flutter.minSdkVersion/minSdk = 26/' android/app/build.gradle.kts \
 && flutter pub add mobile_scanner camera google_mlkit_text_recognition flutter_tesseract_ocr geolocator \
      'permission_handler:^11.4.0' file_picker share_plus csv image \
 && printf '%s\n' '-dontwarn com.google.mlkit.vision.text.chinese.**' '-dontwarn com.google.mlkit.vision.text.devanagari.**' \
      '-dontwarn com.google.mlkit.vision.text.japanese.**' '-dontwarn com.google.mlkit.vision.text.korean.**' \
      > android/app/proguard-rules.pro \
 && flutter build apk --release \
 && cd .. && rm -rf warmup2

# what the final image does not need; from now on Gradle never goes to the network (the sandbox has none)
RUN rm -rf "$ANDROID_HOME/emulator" \
      "$GRADLE_USER_HOME"/caches/*/transforms "$GRADLE_USER_HOME"/caches/build-cache-* \
      "$GRADLE_USER_HOME/daemon" "$GRADLE_USER_HOME/native" /home/sandbox/.dartServer /home/sandbox/.android/cache \
 && mkdir -p "$GRADLE_USER_HOME/init.d" \
 && printf 'gradle.startParameter.offline = true\n' > "$GRADLE_USER_HOME/init.d/offline.gradle"

# --- stage 2: the sandbox -------------------------------------------------------------------------------------------
FROM ubuntu:24.04

ENV LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 LANGUAGE=en_US:en \
    JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 \
    ANDROID_HOME=/opt/android-sdk-linux ANDROID_SDK_ROOT=/opt/android-sdk-linux \
    FLUTTER_HOME=/sdks/flutter FLUTTER_ROOT=/sdks/flutter \
    HOME=/home/sandbox \
    PUB_CACHE=/home/sandbox/.pub-cache \
    GRADLE_USER_HOME=/home/sandbox/.gradle \
    FLUTTER_SUPPRESS_ANALYTICS=true \
    CI=true \
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/opt/android-sdk-linux/cmdline-tools/latest/bin:/opt/android-sdk-linux/platform-tools:/sdks/flutter/bin:/sdks/flutter/bin/cache/dart-sdk/bin

# what `flutter test` (SQLite from the system for sqflite_common_ffi) and the Android release build need
RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-21-jdk-headless git curl ca-certificates unzip zip xz-utils \
      libstdc++6 libglu1-mesa libsqlite3-0 libsqlite3-dev locales file \
 && rm -rf /var/lib/apt/lists/* \
 && echo "en_US.UTF-8 UTF-8" > /etc/locale.gen && locale-gen \
 && useradd --uid 10001 --create-home --home-dir /home/sandbox sandbox \
 && git config --system --add safe.directory '*'

COPY --from=fetch --chown=10001:10001 /sdks/flutter /sdks/flutter
COPY --from=fetch --chown=10001:10001 /opt/android-sdk-linux /opt/android-sdk-linux
COPY --from=fetch --chown=10001:10001 /home/sandbox /home/sandbox

USER 10001
WORKDIR /home/sandbox

# the Flutter tool's own packages: the base image recorded them under /root/.pub-cache (not in this image), so they
# are resolved again into the sandbox's cache; otherwise every offline `flutter pub get` tries to download them
RUN dart pub --suppress-analytics --directory "$FLUTTER_HOME/packages/flutter_tools" get --example
