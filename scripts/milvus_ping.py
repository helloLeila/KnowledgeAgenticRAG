#!/usr/bin/env python3
from pymilvus import MilvusClient
print(MilvusClient("http://localhost:19530").get_server_version())
