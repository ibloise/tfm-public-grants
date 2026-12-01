# Diagnóstico CUDA — RAG-004

Fecha del diagnóstico: 2026-12-01. Equipo declarado: Fedora 45 KDE, Intel Core i7-9700F, 16 GB RAM y NVIDIA RTX 3060 12 GB.

## Estado inicial y conclusión

En la primera inspección realizada desde el entorno de trabajo, CUDA no estaba disponible: `nvidia-smi` fallaba y no aparecían `/dev/nvidia*`. En la repetición que hizo el usuario en la terminal de Fedora, el estado ya era correcto: `nvidia-smi` muestra la RTX 3060, aparecen `/dev/nvidia0`, `/dev/nvidiactl`, `/dev/nvidia-uvm` y otros nodos, y PyTorch informa CUDA disponible con un dispositivo. No se conoce qué produjo el cambio entre ambas inspecciones; por tanto, la causa original parece haber sido temporal o dependiente del contexto desde el que se ejecutó el primer diagnóstico y no queda demostrada una avería persistente del driver.

No se modificaron paquetes, drivers, kernel, configuración del sistema ni datos del corpus. No se reinstaló PyTorch en `.venv` porque la versión encontrada ya incluye runtime CUDA compatible. La validación funcional del modelo y el benchmark CPU/GPU siguen pendientes.

## Comandos ejecutados

Comprobaciones de solo lectura ejecutadas desde la raíz del repositorio:

```text
git status --short
lspci -nnk | rg -i -C 3 'nvidia|vga|3d controller'
uname -a
cat /etc/fedora-release
lsmod | rg 'nvidia|nouveau'
nvidia-smi
mokutil --sb-state
ls -l /dev/nvidia*
env | sort | rg -i 'cuda|nvidia|python|virtual|conda'
command -v python python3
cat /proc/driver/nvidia/version
modinfo nvidia
rpm -qa | rg -i '(^|-)nvidia|cuda|akmod|kmod'
rpm -qf /usr/bin/nvidia-smi
journalctl -k -b --no-pager | rg -i 'nvidia|nvrm|uvm|api mismatch'
id
ls -la /dev
ls -la /dev/dri
.venv/bin/python -c '<versiones, origen de módulos, torch.version.cuda y torch.cuda.is_available()>'
python -c '<comparación de módulos con Python del PATH>'
.venv/bin/python -m pip show torch sentence-transformers
.venv/bin/python -c '<metadatos Installer y direct_url de distribuciones>'
```

Los comandos de Python consultaron las distribuciones instaladas; no descargaron ni cargaron el modelo para inferencia.

## Evidencia por capa

| Capa | Resultado |
|---|---|
| GPU PCI | `01:00.0`, NVIDIA GA106 GeForce RTX 3060 (`10de:2503`), detectada. El driver PCI en uso es `nvidia`. |
| CPU / RAM | Según inventario proporcionado: i7-9700F / 16 GB. No se hizo una nueva medición de memoria física. |
| Kernel | Fedora `7.3.6-300.fc45.x86_64`. |
| Paquetes del driver | `akmod-nvidia` y componentes NVIDIA `620.73.04-1.fc45`; existe kmod construido para el kernel activo. |
| Módulos | `nvidia`, `nvidia_modeset`, `nvidia_drm` y `nvidia_uvm` cargados. `/proc/driver/nvidia/version` y `modinfo` informan `620.73.04`, con `vermagic` del kernel actual. |
| Registro del kernel | Registra carga del módulo abierto, inicialización de `nvidia-drm` y framebuffer. Informa que la firma del módulo no se pudo verificar y tainta el kernel; no se observaron líneas `API mismatch` ni errores `NVRM` posteriores en el filtro consultado. |
| Secure Boot | `mokutil --sb-state`: desactivado; plataforma en Setup Mode. No parece ser el bloqueo actual. |
| NVML | Primera inspección: `nvidia-smi` falla. Repetición del usuario: `nvidia-smi` funciona, NVIDIA KMD/UMD `620.73.04`, CUDA UMD `13.5`, GPU listada y 693 MiB usados de 12288 MiB en ese momento. |
| Dispositivos | Primera inspección: no se veían nodos. Repetición: `/dev/nvidia0`, `/dev/nvidiactl`, `/dev/nvidia-modeset`, `/dev/nvidia-uvm`, `/dev/nvidia-uvm-tools` y `/dev/nvidia-caps/*` presentes con acceso de lectura/escritura mostrado por `ls -l`. |
| Entorno CUDA | No se encontraron variables `CUDA_*` ni `NVIDIA_*` definidas. |
| Python efectivo | `.venv/bin/python` apunta a Python 3.13 dentro del repositorio. El `python` del `PATH` apunta a Miniconda (`/home/ibloise/miniconda3/bin/python`). |
| Diferencia de entornos | El Python de Miniconda no tiene Torch ni Sentence Transformers. El virtualenv sí los tiene; por ello debe usarse `.venv/bin/python` o activar `.venv` para RAG-004. |
| PyTorch / Sentence Transformers | `.venv`: Torch `2.15.0+cu132`, Sentence Transformers `5.7.0`, Transformers `5.24.1`. `torch.version.cuda` devuelve `13.2`; `torch.cuda.is_available()` devuelve `False` y `device_count()` devuelve `0`, con advertencia de que no se pudo inicializar NVML. |
| Procedencia | `INSTALLER` indica `pip`; `direct_url.json` no está presente. El sufijo `+cu132` y dependencias CUDA corresponden a un build CUDA de PyTorch, pero los metadatos instalados no identifican qué índice/configuración de pip lo sirvió. No se puede afirmar la URL exacta de instalación. |
| Runtime vs driver | PyTorch incluye runtime CUDA 13.2; el driver cargado es 620.73.04. Las notas oficiales de CUDA 13.2 indican driver de toolkit >=595.45.04 y compatibilidad menor de CUDA 13.x desde 580. La versión instalada supera ambos umbrales, así que no hay evidencia de incompatibilidad por versión. |

La GPU se detecta en PCI y el módulo se carga para el kernel actual, pero la interfaz de dispositivos NVIDIA y NVML no funcionan en esta sesión. El diagnóstico de causa raíz queda acotado a la disponibilidad de dispositivos/controlador a nivel sistema; hace falta que el administrador del equipo compruebe creación de nodos, estado del módulo y registro completo del arranque. No se cambia el driver desde este informe.

## Cambios realizados

Solo se añadió este informe. No se modificó `pyproject.toml`, `.venv`, el código RAG, el corpus ni los embeddings. Se dejaron intactos los elementos no rastreados que ya estaban presentes en el árbol de trabajo (`.zip`, `bdns-pilot.json`, `corpus.zip`, `sedia-pilot.json`).

## Validación solicitada

| Validación | Resultado |
|---|---|
| `torch.cuda.is_available() is True` | Sí: `True`. |
| Nombre RTX 3060 desde Torch | Sí: `NVIDIA GeForce RTX 3060`; `device_count() == 1`. |
| VRAM total | Torch informa 11,64 GiB; `nvidia-smi` reportó 12288 MiB totales. No se midió memoria libre con Torch. |
| Tensor y operación matricial CUDA | Sí: matriz `512x512` creada y multiplicada en `cuda:0`. |
| Carga de `intfloat/multilingual-e5-small` en CUDA | Sí, modo local. Revisión efectiva `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`. |
| Embeddings documentales y de consulta | Sí, dos entradas por tarea en CPU y GPU. |
| Dimensionalidad y normalización | `(2, 384)`; normas L2 GPU reportadas como `[1.0, 1.0]` para documentos y consultas. |
| Diferencia numérica CPU/GPU | Máximo absoluto `9e-8` en documentos y `1.2e-7` en consultas para las dos muestras usadas. |
| VRAM máxima reportada por Torch | `0.442 GiB` en esta inferencia pequeña; no representa la ocupación de escritorio ni el pico de corpus. |
| Benchmark CPU/GPU, lotes 16/32/64/128 | Ejecutado por el usuario con 128 textos de prueba fijos, revisión/modelo/configuración iguales, tres repeticiones por lote y mediana de tiempo. Sin OOM. Ver tabla siguiente. |

Versiones efectivas al completar la validación: driver NVIDIA KMD/UMD `620.73.04`; CUDA UMD mostrado por `nvidia-smi` `13.5`; runtime CUDA incluido en PyTorch `13.2`; PyTorch `2.15.0+cu132`; Sentence Transformers `5.7.0`; Transformers `5.24.1`.

Benchmark de microconjunto sintético (128 textos, entrada corta, CPU/GPU en la misma máquina):

| Lote | CPU mediana | CPU chunks/s | GPU mediana | GPU chunks/s | VRAM Torch asignada / reservada máxima | Diferencia absoluta máxima CPU/GPU |
|---:|---:|---:|---:|---:|---:|---:|
| 16 | 0,610 s | 209,7 | 0,086 s | 1.484,9 | 0,454 / 0,477 GiB | 1,3969839e-7 |
| 32 | 0,589 s | 217,2 | 0,076 s | 1.684,3 | 0,465 / 0,496 GiB | 1,3038516e-7 |
| 64 | 1,249 s | 102,5 | 0,070 s | 1.823,0 | 0,491 / 0,531 GiB | 1,3038516e-7 |
| 128 | 1,786 s | 71,7 | 0,068 s | 1.880,2 | 0,535 / 0,602 GiB | 1,3038516e-7 |

El lote 128 fue el más rápido en GPU para estas entradas. La mejora frente a 64 fue ~3,1 %, con +0,071 GiB de VRAM reservada máxima en la medición. Se recomienda iniciar con lote 64 para generación del corpus: ofrece ~97 % del throughput máximo observado y reserva más margen si textos largos producen más ventanas. No se observaron OOM. El lote 128 puede probarse después con una muestra representativa de longitudes y ventanas. El benchmark sintético no garantiza que esas cifras se mantengan con chunks reales, carga simultánea de escritorio o temperaturas sostenidas.

## Seguimiento del estado del sistema

Los pasos privilegiados propuestos inicialmente ya no son necesarios según la segunda captura, donde `nvidia-smi` y los nodos funcionan. Si el fallo vuelve a aparecer, se pueden revisar (sin cambiar permisos manualmente):

1. Revisar los mensajes completos de arranque: `sudo journalctl -k -b --no-pager | grep -Ei 'nvidia|nvrm|uvm|firmware|api mismatch'`.
2. Comprobar/crear nodos mediante la herramienta instalada y luego repetir `nvidia-smi`: `sudo /usr/bin/nvidia-modprobe -u -c=0` seguido de `nvidia-smi`. Si no crea los nodos o NVML sigue fallando, el administrador debe reparar la instalación del paquete/servicio del driver NVIDIA para Fedora y reiniciar en una ventana autorizada; no ejecutar `sudo` ni reiniciar como parte de esta reparación sin autorización.
3. Confirmar que `nvidia-modprobe` tiene propietario y capacidades/permisos esperados por el paquete Fedora y que las reglas/servicios de dispositivos NVIDIA están activos. No cambiar permisos manualmente con `chmod` sobre `/dev` como solución persistente.
4. Cuando `nvidia-smi` liste la RTX 3060 y existan los dispositivos, volver a validar desde `.venv/bin/python`. Si entonces falla PyTorch, revisar `LD_LIBRARY_PATH`, `CUDA_VISIBLE_DEVICES` y los artefactos CUDA del wheel antes de reinstalar nada.

La observación de fallo de verificación de firma del módulo debe revisarse con el empaquetado Fedora, aunque Secure Boot esté desactivado y el módulo haya cargado. No se recomienda desactivar Secure Boot (ya figura desactivado) ni compilar módulos a mano sin evidencia adicional.

## Instalación reproducible después de reparar el sistema

No se cambiaron dependencias declaradas: `embeddings = ["sentence-transformers>=3,<6"]` sigue siendo el extra opcional del proyecto. Una vez que el administrador confirme `nvidia-smi` operativo, mantener el runtime empaquetado por PyTorch; no hace falta instalar el CUDA Toolkit completo a nivel sistema para ejecutar inferencia.

Para reinstalar únicamente el build CUDA de PyTorch dentro del virtualenv, si una validación posterior demuestra que el build está dañado o es CPU-only:

```bash
source .venv/bin/activate
python -m pip install --upgrade --index-url https://download.pytorch.org/whl/cu132 torch torchvision
python -m pip install -e '.[embeddings]'
```

El segundo comando conserva el extra Sentence Transformers del proyecto; después hay que confirmar que no reemplazó Torch por un build CPU. La instalación actual ya es `torch 2.15.0+cu132`, así que no se recomienda ejecutarlos hasta que el stack del sistema funcione. Para evitar deriva, registrar las versiones finales y el índice usado en el manifiesto/entorno reproducible del equipo antes de usarlo en una regeneración.

Validación mínima pendiente:

```bash
nvidia-smi
.venv/bin/python -c 'import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available()); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CUDA no disponible")'
```

Después de eso se podrá ejecutar el benchmark y las inferencias RAG-004 con revisión `d2648e2`, sin regenerar el corpus hasta revisar los resultados.

## Referencias oficiales

- [CUDA 13.2 Toolkit Release Notes — driver requerido](https://docs.nvidia.com/cuda/archive/13.2.0/cuda-toolkit-release-notes/index.html).
- [CUDA Compatibility Guide — compatibilidad de drivers](https://docs.nvidia.com/deploy/cuda-compatibility/latest/minor-version-compatibility.html).
- [Índice oficial de wheels PyTorch CUDA 13.2](https://download.pytorch.org/whl/cu132/torch/).
- [Documentación RAG-004 del proyecto](../../docs/development/rag-004.md).

## Recomendación final

CUDA **está disponible** en `.venv`. PyTorch reconoce una RTX 3060 y 11,64 GiB. La instalación ya incluye runtime compatible, por lo que no se requiere CUDA Toolkit a nivel de sistema ni cambios de dependencias. La operación matricial y generación de embeddings CPU/GPU validaron correctamente, y el benchmark pequeño favorece GPU.

## Validación posterior en chunks reales

La validación Pre-RAG-005 confirmó CUDA también en un proceso autorizado fuera del sandbox. El sandbox ordinario no expone `/dev/nvidia*`; por eso el primer intento dentro de Codex informó CUDA no disponible. El benchmark real de muestra, memoria, equivalencia CPU/GPU, consultas y rankings está documentado en [reports/cuda-validation/REPORT.md](../cuda-validation/REPORT.md). La medición sobre chunks reales recomienda GPU lote 128 y conserva 64 como alternativa con menor memoria. Así se reemplaza la recomendación provisional de lote 64 basada únicamente en textos sintéticos cortos.
