"""Interfaz pequeña para adquirir códigos BDNS explícitos."""
import argparse

from .bdns import BDNSClient
from .bdns_acquisition import BDNSAcquirer


def main(argv=None):
    parser = argparse.ArgumentParser(description="Adquiere convocatorias BDNS seleccionadas explícitamente")
    parser.add_argument("numbers", nargs="+", help="números BDNS; no realiza búsquedas masivas")
    parser.add_argument("--directory", required=True, help="directorio raíz del corpus")
    parser.add_argument("--vpd", help="micrositio BDNS (necesario para ZIP)")
    parser.add_argument("--zip", action="store_true", help="conserva también el ZIP oficial")
    args = parser.parse_args(argv)
    with BDNSClient() as client:
        acquirer = BDNSAcquirer(client, directory=args.directory)
        results = acquirer.acquire_many(args.numbers, vpd=args.vpd, download_zip=args.zip)
    for result in results:
        coverage = result["coverage"]
        print(f"{result['number']}: {coverage['downloaded_count']} descargados, "
              f"{coverage['reused_count']} reutilizados, {len(coverage['failed'])} fallidos")


if __name__ == "__main__":
    main()
