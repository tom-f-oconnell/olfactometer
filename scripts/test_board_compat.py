#!/usr/bin/env python3

import argparse
from subprocess import run, PIPE

from olfactometer.upload import main as upload_main


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('-v', '--verbose', action='store_true', default=False,
        help='make arduino-cli compilation verbose'
    )
    args = parser.parse_args()

    # This will only iterate over boards that fall under the "cores" arduino-cli
    # already has installed on your computer (likely just 'avr' or maybe also
    # 'megaavr'). To find more cores to try, run:
    # arduino-cli core update-index
    # arduino-cli core search
    # arduino-cli core install <cores to install>
    p = run('arduino-cli board listall'.split(), stdout=PIPE, check=True)
    # might not work on windows?
    lines = str(p.stdout).split('\\n')[1:-2]
    fqbns = [x.strip().split()[-1].strip() for x in lines]
    print('FQBNs that will be tested:')
    for f in fqbns:
        print(f)
    print()

    '''
    fqbns = [
        'arduino:avr:mega',
        'arduino:avr:nano',
        'arduino:megaavr:nona4809'
    ]
    '''

    succeeded = []
    failed = []
    for f in fqbns:
        print(f'{f}: ', end='')
        try:
            upload_main(fqbn=f, dry_run=True)
            succeeded.append(f)
        except RuntimeError:
            failed.append(f)

    print()
    print('Succeeded:')
    for f in succeeded:
        print(f)
    print()
    print('Failed:')
    for f in failed:
        print(f)


if __name__ == '__main__':
    main()

