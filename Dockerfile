# syntax=docker/dockerfile:1

FROM python:3.11-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 ethtool \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock.txt requirements-dev.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.lock.txt

# Build C++ rt-core dengan pylon SDK dan OpenCV dev. Stage ini juga menjadi
# basis target dev agar perubahan native/ dapat dibangun ulang di container.
FROM base AS cpp-build
ARG PYLON_VERSION=7.5.0.15658
ARG PYLON_SDK_URL=https://downloads-ctf.baslerweb.com/dg51pdwahxgw/16EbjATpV78LtOFUQ1VpJM/ab3db40227afb59df3eb1cccf0c5addc/pylon-7.5.0.15658-linux-x86_64_debs.tar.gz
ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential cmake ninja-build pkg-config curl ca-certificates \
        libopencv-dev libyaml-cpp-dev libgtest-dev nlohmann-json3-dev \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /tmp/pylon-debs \
    && curl -fSL --retry 3 -o /tmp/pylon.tar.gz "${PYLON_SDK_URL}" \
    && tar -xzf /tmp/pylon.tar.gz -C /tmp/pylon-debs \
    && dpkg-deb -x /tmp/pylon-debs/pylon_*_amd64.deb / \
    && rm -rf /tmp/pylon-debs /tmp/pylon.tar.gz

COPY native/ /src/native/

# Sanitizer gate: test gtest dengan ASan + UBSan. Test tidak menautkan pylon,
# tetapi target rt-core/probe tetap dibangun untuk memastikan SDK terdeteksi.
RUN cmake -S /src/native -B /build-sanitize -G Ninja \
        -DCMAKE_BUILD_TYPE=Debug \
        -Dpylon_DIR=/opt/pylon/share/pylon/cmake \
        -DENABLE_SANITIZERS=ON \
    && cmake --build /build-sanitize -j"$(nproc)" \
    && cd /build-sanitize \
    && ASAN_OPTIONS=detect_leaks=1 UBSAN_OPTIONS=halt_on_error=1 \
       ctest --output-on-failure

RUN cmake -S /src/native -B /build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -Dpylon_DIR=/opt/pylon/share/pylon/cmake \
        -DCMAKE_BUILD_RPATH="/opt/pylon/lib;/opt/pylon/lib/gentlproducer/gtl" \
    && cmake --build /build -j"$(nproc)"

# Runtime pylon minimal untuk GigE C++: library inti + GenTL producer + log.
RUN mkdir -p /pylon-runtime/opt/pylon/lib/gentlproducer/gtl \
             /pylon-runtime/opt/pylon/share/pylon \
    && cp -a /opt/pylon/lib/libpylonbase.so* \
             /opt/pylon/lib/libpylonutility.so* \
             /opt/pylon/lib/libGenApi_gcc_v3_1_Basler_pylon.so* \
             /opt/pylon/lib/libGCBase_gcc_v3_1_Basler_pylon.so* \
             /opt/pylon/lib/libLog_gcc_v3_1_Basler_pylon.so* \
             /opt/pylon/lib/liblog4cpp_gcc_v3_1_Basler_pylon.so* \
             /opt/pylon/lib/libMathParser_gcc_v3_1_Basler_pylon.so* \
             /opt/pylon/lib/libXmlParser_gcc_v3_1_Basler_pylon.so* \
             /opt/pylon/lib/libNodeMapData_gcc_v3_1_Basler_pylon.so* \
             /opt/pylon/lib/libpylon_TL_gige.so* \
             /opt/pylon/lib/libgxapi.so.14.3.1 \
             /opt/pylon/lib/libuxapi.so.13.0.1 \
             /opt/pylon/lib/libpylonc.so.8.0.0 \
             /pylon-runtime/opt/pylon/lib/ \
    && cp -a /opt/pylon/lib/gentlproducer/gtl/ProducerGEV.cti \
             /pylon-runtime/opt/pylon/lib/gentlproducer/gtl/ \
    && cp -a /opt/pylon/share/pylon/log \
             /opt/pylon/share/pylon/licenses \
             /opt/pylon/share/pylon/VersionInfo.txt \
             /pylon-runtime/opt/pylon/share/pylon/ \
    && ln -sf libgxapi.so.14.3.1 /pylon-runtime/opt/pylon/lib/libgxapi.so.14.3 \
    && ln -sf libuxapi.so.13.0.1 /pylon-runtime/opt/pylon/lib/libuxapi.so.13.0 \
    && ln -sf libpylonc.so.8.0.0 /pylon-runtime/opt/pylon/lib/libpylonc.so.8.0

FROM cpp-build AS dev
RUN pip install --no-cache-dir -r /app/requirements-dev.txt
COPY src/ /app/src/
COPY tests/ /app/tests/
COPY scripts/ /app/scripts/
COPY docker/ /app/docker/
COPY native/ /app/native/
RUN chmod +x /app/docker/*.sh \
    && mkdir -p /app/bin \
    && cp /build/rt_core /app/bin/rt-core \
    && cp /build/probe /app/bin/probe
ENV APP_CONFIG=/app/configs/default.yaml \
    PYLON_ROOT=/opt/pylon
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["/app/docker/dev.sh"]

FROM base AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libopencv-core410 libopencv-imgproc410 libopencv-imgcodecs410 \
        libyaml-cpp0.8 libusb-1.0-0 libxml2 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=cpp-build /pylon-runtime/opt/pylon /opt/pylon
ENV PYLON_ROOT=/opt/pylon
COPY --from=cpp-build /build/rt_core /app/bin/rt-core
COPY --from=cpp-build /build/probe /app/bin/probe
COPY src/ /app/src/
COPY configs/ /app/configs/
COPY scripts/ /app/scripts/
COPY docker/ /app/docker/
RUN chmod +x /app/docker/*.sh
ENV APP_CONFIG=/app/configs/default.yaml
EXPOSE 8080
LABEL pylon.version="7.5.0.15658" \
      opencv.version="4.10.0+dfsg-5" \
      rtcore.binary="/app/bin/rt-core"
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["/app/docker/start.sh"]
