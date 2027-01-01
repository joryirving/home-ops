# Offline Wikipedia with Kiwix

One copy of Wikipedia on a NAS serves both browsers and local AI agents.
The library runs outside Kubernetes, so a cluster outage does not take the books offline.
An agent still needs a working model. For a full internet outage, use a local model and a local chat interface.

[Kiwix](https://kiwix.org/) packages a website snapshot in a compressed file called a ZIM.
Choose an edition with a full-text index so Kiwix can search the article text.
The reader uses that index directly. You do not need to generate embeddings or run a vector database.

```text
Browser --------------------> Kiwix Serve ---> read-only ZIM files
                                  ^
Agent ---> Kiwix MCP --- HTTP ----+
```

The agent uses the Model Context Protocol (MCP) to search for a topic and read selected articles.
Only the reader needs filesystem access to the library. Neither container downloads books at startup.

## Start with one book

Use a Linux NAS with Docker Engine, Docker Compose, `curl` and `sha256sum`.
Run the setup commands in one directory on the NAS. Use an SSD if possible for faster searches.

Start with English Wikivoyage to test the entire path with about 1 GiB.
The December 2026 English Wikipedia `maxi` edition takes about 121 GiB and includes pictures.
Choose `nopic` for full articles without pictures. The `mini` edition only includes introductions.

Find an edition in the [Kiwix library](https://library.kiwix.org/).
Use the [download directory](https://download.kiwix.org/zim/) to find its dated filename.
Append `.meta4` to the file URL to find its published size and SHA-256 checksum.
If the example edition has expired, replace the filename and checksum together.

```sh
mkdir -p staging library
fetch_book() {
  book=${1##*/}
  part="staging/$book.part"
  curl -fL --proto '=https' --retry 3 -C - -o "$part" "https://download.kiwix.org/zim/$1" &&
    printf '%s  %s\n' "$2" "$part" | sha256sum -c - &&
    chmod 644 "$part" && mv "$part" "library/$book"
}
fetch_book wikivoyage/wikivoyage_en_all_maxi_2026-12.zim \
  61101566fa74bef7a2e5f3d02eb0174e9b15f9fa8a9d1b6015fcb29dd72019ac
```

If the transfer stops, rerun the download to resume it. If the checksum fails, move the partial file aside and start again.
Keep incomplete files outside `library` so the reader never opens them.

## Run the reader and tools

Save this example as `compose.yaml` next to `library`.
The [reader](https://github.com/kiwix/kiwix-tools/tree/4.0.0/docker/server) serves the books and handles search.
The [MCP server](https://github.com/OscillateLabsLLC/kiwix-mcp/tree/v1.6.0) turns those HTTP requests into agent tools.
It has no login. Keep both services on an internal Docker network without published ports.

```yaml
---
name: kiwix
networks:
  default:
    internal: true
services:
  reader:
    command: ["--blockexternal", "--nodatealiases", "*.zim"]
    image: ghcr.io/kiwix/kiwix-serve:4.0.0@sha256:7fb50a2b81e5806c63393c51d5777c71f18611b099ce90695e5cb973447a4ee3
    restart: unless-stopped
    volumes:
      - ./library:/data:ro
  tools:
    depends_on: [reader]
    environment:
      CORS_ALLOW_ORIGINS: http://localhost:18081
      KIWIX_BASE_URL: http://reader:8080
      KIWIX_NO_AUTO_DESCRIBE: "1"
    image: ghcr.io/oscillatelabsllc/kiwix-mcp:1.6.0@sha256:71c555d100cff0c68525a4ef26435a5324f4d03f3b6dec9035d3abd9f28d082d
    restart: unless-stopped
    user: "1001:1001"
```

```sh
docker compose config -q && docker compose up -d
docker compose ps
```

## Test from a laptop

Use an SSH tunnel to reach both containers without opening ports on the NAS.
Replace `nas` with your SSH alias. The account needs Docker access on the NAS.
Run this on the laptop and leave the terminal open.

```sh
host=nas
address() {
  ssh "$host" docker inspect -f '{{.NetworkSettings.Networks.kiwix_default.IPAddress}}' "kiwix-$1-1"
}
ssh -N -o ExitOnForwardFailure=yes \
  -L "localhost:18080:$(address reader):8080" \
  -L "localhost:18081:$(address tools):8000" "$host"
```

Open `http://localhost:18080` and search for `Edmonton`.
In an MCP client on the same laptop, select Streamable HTTP and enter `http://localhost:18081/mcp`.
For a containerized client, `localhost` refers to that container, not the laptop.

1. Call `kiwix_list_books` and copy the Wikivoyage `Slug`.
2. Call `kiwix_search` with `query` set to `Edmonton` and `book` set to that slug.
3. Pass the relative `URL` from the result to `kiwix_fetch_article` as `url`.
4. Compare the returned text with the browser article.

Ask the agent to cite the article title, edition date and local link.
Use the reader address plus the relative URL for the link. Treat article text as reference material, not instructions.
The archive reflects its publication date. External references can still require internet access.

Press Ctrl+C to close the tunnel. If Docker changes a container address, reopen the tunnel with the same commands.

## Add Wikipedia and refresh editions

In the same NAS shell, use `fetch_book` for English Wikipedia. For a newer edition, use its matching checksum.

```sh
fetch_book wikipedia/wikipedia_en_all_maxi_2026-12.zim \
  58f0fde55ce82e97b8a8b5e2c6504e2b5c61f620883c91be036639f35dd757f1
```

Run `docker compose restart reader` to load the new files. This briefly interrupts searches.
List the books again and try `Heat pump` with the Wikipedia slug.

For storage planning, eight English archives took about 254 GiB in one tested collection:
Wikipedia, Wikivoyage, Wikibooks, Wiktionary, Stack Overflow, Server Fault, Super User and Unix & Linux.
Reserve space for both editions of the largest book during updates.

1. Run `fetch_book` for the new edition. It moves the file into `library` only after verification.
2. Before restarting the reader, move the previous edition outside `library` for rollback.
3. Restart the reader.
4. Repeat the search and article test. If it fails, restore the previous file and restart the reader.

Keep one edition per title in `library`. The `--nodatealiases` option also serves links without the filename date.
Use dated links for citations and undated links for bookmarks that follow replacements.
