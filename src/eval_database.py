"""Private native PostgreSQL cluster for synthetic acceptance; never user DB."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import socket
import subprocess
import psycopg


@contextmanager
def synthetic_postgres(directory):
    directory = Path(directory).resolve()
    if directory.exists():
        raise ValueError('Evaluation database requires a new directory')
    executable = shutil.which('initdb') or 'E:/PostgreSQL/18/bin/initdb.exe'
    binary = Path(executable).parent
    if not Path(executable).is_file():
        raise RuntimeError('PostgreSQL initdb tools are required for SQL acceptance')
    directory.mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    data = directory / 'pgdata'
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    initialized = subprocess.run([str(binary/'initdb'), '-D', str(data), '-U', 'eval_admin', '-A', 'trust', '--encoding=UTF8', '--locale=C'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, **options)
    if initialized.returncode:
        raise RuntimeError('Private evaluation initdb failed')
    running = False
    try:
        subprocess.run([str(binary/'pg_ctl'), '-D', str(data), '-l', str(directory/'postgres.log'), '-o',
            f'-h 127.0.0.1 -p {port} -F', '-w', 'start'], check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, **options)
        running = True
        admin = dict(host='127.0.0.1', port=port, user='eval_admin', dbname='postgres', autocommit=True)
        with psycopg.connect(**admin) as conn:
            conn.execute('CREATE ROLE eval_reader LOGIN')
            conn.execute('CREATE SCHEMA olist')
            conn.execute('CREATE TABLE olist.customers(customer_id text PRIMARY KEY,customer_unique_id text,customer_state text)')
            conn.execute('CREATE TABLE olist.orders(order_id text PRIMARY KEY,customer_id text,order_status text,order_purchase_timestamp timestamp)')
            conn.execute('CREATE TABLE olist.order_items(order_id text,order_item_id int,price numeric,freight_value numeric)')
            conn.execute('CREATE TABLE olist.order_payments(order_id text,payment_sequential int,payment_value numeric)')
            conn.execute("INSERT INTO olist.customers VALUES ('c1','u1','SP'),('c2','u2','RJ'),('c3','u1','SP')")
            conn.execute("INSERT INTO olist.orders VALUES ('o1','c1','delivered','2017-01-10'),('o2','c2','delivered','2017-02-10'),('o3','c3','delivered','2018-01-01'),('o4','c1','cancelled','2017-01-15')")
            conn.execute("INSERT INTO olist.order_items VALUES ('o1',1,10,1),('o1',2,20,2),('o2',1,40,4),('o3',1,100,10),('o4',1,999,99)")
            conn.execute("INSERT INTO olist.order_payments VALUES ('o1',1,12),('o1',2,21),('o2',1,44),('o3',1,110),('o4',1,1098)")
            conn.execute('GRANT USAGE ON SCHEMA olist TO eval_reader')
            conn.execute('GRANT SELECT ON ALL TABLES IN SCHEMA olist TO eval_reader')
            conn.execute("ALTER ROLE eval_reader SET default_transaction_read_only=on")
        yield dict(db_enabled=True, db_host='127.0.0.1', db_port=port, db_name='postgres',
                   db_user='eval_reader', db_password='synthetic-trust-placeholder'), admin
    finally:
        if running:
            subprocess.run([str(binary/'pg_ctl'), '-D', str(data), '-m', 'immediate', '-w', 'stop'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=True, **options)
