#!/bin/sh
# Render S3 identity config from env so credentials are not committed to the repo.
set -e
sed -e "s|__ACCESS_KEY__|${S3_ACCESS_KEY}|" -e "s|__SECRET_KEY__|${S3_SECRET_KEY}|" \
  /etc/seaweedfs/s3.json.template > /tmp/s3.json
exec weed server -dir=/data -s3 -s3.port=9000 -s3.config=/tmp/s3.json -master.volumeSizeLimitMB=1024 -volume.max=0
