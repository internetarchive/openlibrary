FROM golang:1.27-alpine AS build
WORKDIR /src
COPY go.mod *.go *.js *.tmpl ./
RUN --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /mockservices .

FROM scratch
COPY --from=axllent/mailpit:v1.34.1 /mailpit /
COPY --from=build /mockservices /
# Creates /tmp, where mailpit keeps its database
WORKDIR /tmp

# Mock on 8090, with mailpit's web UI on every path it doesn't have; mailpit SMTP on 1025, and web UI on 8025
EXPOSE 8090 1025 8025

CMD ["/mockservices", "-mailpit", "/mailpit"]
