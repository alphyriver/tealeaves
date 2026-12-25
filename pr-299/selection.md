# Selecting people and acting on them, on the demo seed

| Where | Check | Holds |
|---|---|---|
| desktop | with nobody selected the bar says what selecting does | yes |
| desktop | each checkbox is named after its person | yes |
| desktop | a checkbox is at least 24 px to press | yes |
| desktop | Space selects a row, and the count says so | yes |
| desktop | the count is a polite live region | yes |
| desktop | Merge waits for a second person | yes |
| desktop | Enter on a checkbox sends nothing | yes |
| desktop | with two, Merge can be pressed | yes |
| desktop | the list and the bar never move | yes |
| desktop | the buttons are tall enough to press | yes |
| desktop | Clear empties the selection and keeps the focus at the bar | **no**: `<form class="pickbar" id="pickbar" method="post" action="/people/act" data-once="" tabinde` |
| desktop | the bar stays in view while the list scrolls | yes |
| desktop | moving back up by keyboard never ends under the bar | yes |
| desktop | on a very low screen the bar scrolls away with the page | yes |
| desktop | a search keeps the selection and says who isn't on the page | yes |
| desktop | someone found by another search joins it | yes |
| desktop | so does another page of the list | yes |
| desktop | a reload keeps it | yes |
| desktop | so do the tracked people | yes |
| desktop | Back shows both selected again | yes |
| desktop | the browser keeps ids, never names | yes |
| desktop | Merge opens a page that names both and asks | yes |
| desktop | Cancel comes back with both still selected | yes |
| desktop | another tab starts with nobody selected | yes |
| desktop | a person's page says tracking stopped and offers Undo | yes |
| desktop | Undo tracks them again | yes |
| desktop | a request that fails keeps the selection | yes |
| desktop | two quick presses send it once | yes |
| desktop | the page says who was tracked | yes |
| desktop | and puts the focus there, in view | yes |
| desktop | the list comes back as it was, with nobody selected | yes |
| desktop | reloading that page keeps a new selection | yes |
| desktop | Tab leads on to Undo | yes |
| desktop | Undo puts them back in the list | yes |
| desktop | after a merge nobody is selected | yes |
| phone | with nobody selected the bar says what selecting does | yes |
| phone | each checkbox is named after its person | yes |
| phone | a checkbox is at least 44 px to press | yes |
| phone | Space selects a row, and the count says so | yes |
| phone | the count is a polite live region | yes |
| phone | Merge waits for a second person | yes |
| phone | Enter on a checkbox sends nothing | yes |
| phone | with two, Merge can be pressed | yes |
| phone | the list and the bar never move | yes |
| phone | the buttons are tall enough to press | yes |
| phone | Clear empties the selection and keeps the focus at the bar | **no**: `<form class="pickbar" id="pickbar" method="post" action="/people/act" data-once="" tabinde` |
| phone | the bar stays in view while the list scrolls | yes |
| phone | moving back up by keyboard never ends under the bar | yes |
| phone | on a very low screen the bar scrolls away with the page | yes |
| phone | a search keeps the selection and says who isn't on the page | yes |
| phone | someone found by another search joins it | yes |
| phone | so does another page of the list | yes |
| phone | a reload keeps it | yes |
| phone | so do the tracked people | yes |
| phone | Back shows both selected again | yes |
| phone | the browser keeps ids, never names | yes |
| phone | Merge opens a page that names both and asks | yes |
| phone | Cancel comes back with both still selected | yes |
| phone | another tab starts with nobody selected | yes |
| phone | a person's page says tracking stopped and offers Undo | yes |
| phone | Undo tracks them again | yes |
| phone | a request that fails keeps the selection | yes |
| phone | two quick presses send it once | yes |
| phone | the page says who was tracked | yes |
| phone | and puts the focus there, in view | yes |
| phone | the list comes back as it was, with nobody selected | yes |
| phone | reloading that page keeps a new selection | yes |
| phone | Tab leads on to Undo | yes |
| phone | Undo puts them back in the list | yes |
| phone | after a merge nobody is selected | yes |
| narrow | /people fits a 390 px screen with people selected | yes |
| narrow | /people?tracked=all fits a 390 px screen with people selected | yes |
| narrow | /people?who=excluded fits a 390 px screen with people selected | yes |
| narrow | /people fits a 320 px screen with people selected | yes |
| narrow | /people?tracked=all fits a 320 px screen with people selected | yes |
| narrow | /people?who=excluded fits a 320 px screen with people selected | yes |
| desktop | with the browser's storage blocked, selecting on one page still works | yes |
