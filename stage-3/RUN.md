# Running Exposure Service (Stage 1)

## Build container
```sh
podman build -t exposure-stage1 .
```

## Run container
```sh
podman run --rm -p 8080:8080 -e PORT=8080 --network=host exposure-stage1
```

## Verify health
```sh
curl http://localhost:8080/health
```
