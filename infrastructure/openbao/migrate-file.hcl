storage_source "file" {
  path = "/legacy"
}

storage_destination "raft" {
  path = "/openbao/data"
  node_id = "tod-openbao"
}

cluster_addr = "http://127.0.0.1:8201"
