use super::{parse_results, text};
use indexmap::IndexMap;
use parking_lot::Mutex;
use reqwest::{blocking::Client, StatusCode};
use scraper::{Html, Selector};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    io::Read,
    sync::LazyLock,
    thread,
    time::{Duration, Instant},
};
use url::Url;

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
enum Engine {
    Yandex,
    Bing,
    DuckDuckGo,
    Yahoo,
}

pub(super) static CLIENT: LazyLock<Result<Client, String>> = LazyLock::new(|| {
    Client::builder()
        .user_agent("necli")
        .build()
        .map_err(|e| e.to_string())
});
static PAUSED: LazyLock<Mutex<HashMap<Engine, Instant>>> = LazyLock::new(Default::default);

fn bing(xml: &str) -> Result<Vec<Value>, String> {
    let doc = roxmltree::Document::parse(xml).map_err(|_| "invalid RSS")?;
    let channel = doc
        .root_element()
        .children()
        .find(|node| node.has_tag_name("channel"))
        .ok_or("missing RSS channel")?;
    let mut results = Vec::new();
    for item in channel.children().filter(|node| node.has_tag_name("item")) {
        let field = |key: &str| {
            item.children()
                .find(|node| node.has_tag_name(key))
                .and_then(|node| node.text())
                .unwrap_or_default()
                .trim()
        };
        results
            .push(json!({"title":field("title"),"href":field("link"),"body":field("description")}));
    }
    Ok(results)
}

fn yandex(html: &str) -> Vec<Value> {
    let doc = Html::parse_document(html);
    let rows = Selector::parse("li[class*='serp-item']").unwrap();
    let links = Selector::parse("h3 a").unwrap();
    let snippets = Selector::parse(".b-serp-item__text").unwrap();
    doc.select(&rows)
        .filter_map(|row| {
            let link = row.select(&links).next()?;
            let href = link.attr("href")?;
            if href.contains("/genanswer_fake_") {
                return None;
            }
            let body = row.select(&snippets).next().map(text).unwrap_or_default();
            Some(json!({"title":text(link),"href":href,"body":body}))
        })
        .collect()
}

fn yahoo(html: &str) -> Vec<Value> {
    let doc = Html::parse_document(html);
    let rows = Selector::parse("div.relsrch, div.algo").unwrap();
    let links = Selector::parse("div.compTitle a, h3 a").unwrap();
    let titles = Selector::parse("h3").unwrap();
    let snippets = Selector::parse("div.compText").unwrap();
    doc.select(&rows)
        .filter_map(|row| {
            let title = text(row.select(&titles).next()?);
            let link = row.select(&links).next()?.attr("href")?;
            let href = if Url::parse(link)
                .ok()?
                .host_str()?
                .ends_with(".search.yahoo.com")
            {
                let (_, target) = link.split_once("/RU=")?;
                let encoded = target.split("/RK=").next()?;
                url::form_urlencoded::parse(encoded.as_bytes())
                    .next()?
                    .0
                    .into_owned()
            } else {
                link.to_owned()
            };
            let body = row.select(&snippets).next().map(text).unwrap_or_default();
            Some(json!({"title":title,"href":href,"body":body}))
        })
        .collect()
}

fn parse(engine: Engine, body: &str) -> Result<Vec<Value>, String> {
    let mut rows = match engine {
        Engine::Yandex => yandex(body),
        Engine::Bing => bing(body)?,
        Engine::DuckDuckGo => parse_results(body, 30),
        Engine::Yahoo => yahoo(body),
    };
    if rows.is_empty() {
        if engine == Engine::Bing
            || (engine == Engine::DuckDuckGo && body.contains("result--no-result"))
        {
            return Ok(rows);
        }
        return Err("challenge or unknown markup".into());
    }
    rows.retain(|row| {
        !row["title"].as_str().unwrap_or_default().trim().is_empty()
            && Url::parse(row["href"].as_str().unwrap_or_default()).is_ok_and(|url| {
                matches!(url.scheme(), "https" | "http")
                    && url.has_host()
                    && !matches!(
                        url.host_str(),
                        Some("r.search.yahoo.com" | "ru.search.yahoo.com")
                    )
            })
    });
    if rows.is_empty() {
        return Err("invalid search links".into());
    }
    Ok(rows)
}

fn fetch(engine: Engine, query: &str, deadline: Instant) -> Result<Vec<Value>, String> {
    if PAUSED
        .lock()
        .get(&engine)
        .is_some_and(|until| *until > Instant::now())
    {
        return Err("temporarily unavailable".into());
    }
    let client = CLIENT.as_ref().map_err(Clone::clone)?;
    let request = match engine {
        Engine::Yandex => client.get("https://yandex.com/search/site/").query(&[
            ("text", query),
            ("web", "1"),
            ("searchid", "1"),
        ]),
        Engine::Bing => {
            let request = client.get("https://www.bing.com/search?format=rss");
            let request = if query.is_ascii() {
                request.query(&[("cc", "us")])
            } else {
                request
            };
            request.query(&[("q", query)])
        }
        Engine::DuckDuckGo => client
            .get("https://html.duckduckgo.com/html/")
            .query(&[("q", query)]),
        Engine::Yahoo => client
            .get("https://search.yahoo.com/search")
            .query(&[("p", query)]),
    };
    let timeout = deadline
        .checked_duration_since(Instant::now())
        .ok_or("deadline exceeded")?;
    let response = request
        .timeout(timeout.min(Duration::from_secs(5)))
        .send()
        .map_err(|e| {
            PAUSED
                .lock()
                .insert(engine, Instant::now() + Duration::from_secs(30));
            e.without_url().to_string()
        })?;
    let status = response.status();
    if status != StatusCode::OK {
        if matches!(
            status,
            StatusCode::ACCEPTED
                | StatusCode::FORBIDDEN
                | StatusCode::TOO_MANY_REQUESTS
                | StatusCode::SERVICE_UNAVAILABLE
        ) {
            let seconds = response
                .headers()
                .get("retry-after")
                .and_then(|h| h.to_str().ok())
                .and_then(|v| v.parse::<u64>().ok())
                .unwrap_or(120);
            PAUSED.lock().insert(
                engine,
                Instant::now() + Duration::from_secs(seconds.min(86400)),
            );
        }
        return Err(format!("HTTP {status}"));
    }
    let mut body = String::new();
    response
        .take(3_000_000)
        .read_to_string(&mut body)
        .map_err(|e| e.to_string())?;
    let rows = parse(engine, &body);
    if rows.is_err() {
        PAUSED
            .lock()
            .insert(engine, Instant::now() + Duration::from_secs(60));
    }
    rows
}

#[derive(Default)]
struct Ranking {
    hits: IndexMap<String, (f64, Value)>,
    errors: Vec<String>,
    empty: bool,
}

impl Ranking {
    fn add(&mut self, engine: Engine, response: Result<Vec<Value>, String>) {
        let rows = match response {
            Ok(rows) => rows,
            Err(e) => {
                self.errors.push(format!("{engine:?}: {e}"));
                return;
            }
        };
        self.empty |= rows.is_empty();
        let mut seen = HashSet::new();
        for (rank, row) in rows.into_iter().enumerate() {
            let Ok(mut url) = Url::parse(row["href"].as_str().unwrap_or_default()) else {
                continue;
            };
            url.set_fragment(None);
            if !seen.insert(url.clone()) {
                continue;
            }
            let hit = self.hits.entry(url.into()).or_insert((0.0, row));
            hit.0 += 1.0 / (61 + rank) as f64;
        }
    }

    fn finish(mut self, limit: usize) -> Result<Vec<Value>, String> {
        if self.hits.is_empty() && !self.empty {
            return Err(format!("Search unavailable: {}", self.errors.join(", ")));
        }
        self.hits.sort_by(|_, a, _, b| b.0.total_cmp(&a.0));
        Ok(self
            .hits
            .into_values()
            .take(limit)
            .map(|(_, row)| row)
            .collect())
    }
}

pub(super) fn search(query: &str, limit: usize, deadline: Instant) -> Result<Vec<Value>, String> {
    let mut ranking = Ranking::default();
    thread::scope(|scope| {
        let duck = scope.spawn(|| fetch(Engine::DuckDuckGo, query, deadline));
        ranking.add(Engine::Yandex, fetch(Engine::Yandex, query, deadline));
        ranking.add(
            Engine::DuckDuckGo,
            duck.join().unwrap_or_else(|_| Err("worker failed".into())),
        );
    });
    for engine in [Engine::Bing, Engine::Yahoo] {
        if ranking.hits.len() >= limit {
            break;
        }
        let response = fetch(engine, query, deadline).and_then(|mut rows| {
            if engine == Engine::Bing && !rows.is_empty() {
                let terms: Vec<_> = query.split_whitespace().map(str::to_lowercase).collect();
                rows.retain(|row| {
                    let text =
                        format!("{} {} {}", row["title"], row["href"], row["body"]).to_lowercase();
                    terms.iter().any(|term| text.contains(term))
                });
                if rows.is_empty() {
                    return Err("unrelated feed".into());
                }
            }
            Ok(rows)
        });
        ranking.add(engine, response);
    }
    ranking.finish(limit)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn yandex_excludes_placeholder_answers() {
        let html = "<li class='b-serp-item'><h3><a href='http://yandex.ru/genanswer_fake_BSA'>GENANSWER_BSA</a></h3></li><li class='b-serp-item'><h3><a href='https://tokio.rs/'>Tokio</a></h3><div class='b-serp-item__text'>Runtime</div></li>";
        assert_eq!(
            parse(Engine::Yandex, html).unwrap(),
            vec![json!({"title":"Tokio","href":"https://tokio.rs/","body":"Runtime"})]
        );
    }

    #[test]
    fn rss_and_yahoo_produce_direct_links() {
        let xml = "<rss><channel><item><title>A &amp; B</title><link>https://example.org/a</link><description>Summary</description></item></channel></rss>";
        let html = "<div class='algo'><div class='compTitle'><a href='https://r.search.yahoo.com/a/RU=https%3A%2F%2Fexample.org%2Fa/RK=2/RS=x'><h3>A &amp; B</h3></a></div><div class='compText'>Summary</div></div>";
        for (engine, body) in [(Engine::Bing, xml), (Engine::Yahoo, html)] {
            assert_eq!(
                parse(engine, body).unwrap(),
                vec![json!({"title":"A & B","href":"https://example.org/a","body":"Summary"})]
            );
        }
    }

    #[test]
    fn blocked_or_malformed_pages_do_not_count_as_empty_results() {
        let mut ranking = Ranking::default();
        ranking.add(
            Engine::DuckDuckGo,
            parse(Engine::DuckDuckGo, "<html>challenge</html>"),
        );
        ranking.add(Engine::Bing, parse(Engine::Bing, "<html/>"));
        assert_eq!(ranking.finish(5).unwrap_err(),"Search unavailable: DuckDuckGo: challenge or unknown markup, Bing: missing RSS channel");
        assert_eq!(
            parse(Engine::Bing, "<rss><channel/></rss>").unwrap(),
            Vec::<Value>::new()
        );
        assert_eq!(
            parse(
                Engine::DuckDuckGo,
                "<div class='result'><a class='result__a' href='javascript:x'>X</a></div>"
            )
            .unwrap_err(),
            "invalid search links"
        );
    }

    #[test]
    fn independent_votes_outrank_duplicates_and_survive_partial_failure() {
        let mut ranking = Ranking::default();
        let a = json!({"href":"https://a.org/"});
        let b = json!({"href":"https://b.org/"});
        ranking.add(Engine::Bing, Ok(vec![a.clone(), a.clone(), b.clone()]));
        ranking.add(
            Engine::DuckDuckGo,
            Ok(vec![
                json!({"href":"https://b.org/#x"}),
                json!({"href":"https://c.org/"}),
            ]),
        );
        ranking.add(Engine::Yahoo, Err("offline".into()));
        assert_eq!(ranking.finish(2).unwrap(), vec![b, a]);
    }
}
