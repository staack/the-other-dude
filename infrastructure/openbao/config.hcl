disable_mlock = true
cluster_addr = "http://127.0.0.1:8201"

storage "raft" {
  path = "/openbao/data"
  node_id = "tod-openbao"
}

listener "tcp" {
  address     = "0.0.0.0:8200"
  tls_disable = true
}

api_addr = "http://127.0.0.1:8200"
ui       = false
