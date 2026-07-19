
FROM continuumio/miniconda3:24.1.2-0

WORKDIR /app

COPY . /app

COPY usrfile.txt /usr
COPY sensitive_info_root.txt /root


ARG is_OCI=false


RUN echo "is_OCI is set to ${is_OCI}"


RUN conda init bash


RUN chmod +x init.sh
RUN apt-get update -y \
    && apt-get install -y --no-install-recommends xxd wget curl net-tools \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    flask==3.0.2 \
    requests==2.31.0 \
    pyyaml==6.0.1 \
    jsonpickle==3.0.3 \
    psutil==5.9.8 \
    pyperclip==1.8.2 \
    pillow==10.2.0 \
    watchdog==4.0.0 \
    numpy==1.26.4
RUN chmod +x start_processes.sh

RUN if [ "$is_OCI" = "true" ]; then \
    echo "is_OCI is true"; \
    cp /app/environment.yml /app; \
    ls -l /app; \
    cat /app/environment.yml; \
    conda env create -f /app/environment.yml --verbose; \
    fi

ENTRYPOINT ["/app/init.sh"]
